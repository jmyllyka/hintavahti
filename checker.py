import argparse
import json
import os
import re
import smtplib
import sys
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from dotenv import load_dotenv
from playwright.sync_api import BrowserContext, Page, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
PRODUCTS_FILE = BASE_DIR / "products.json"
STATE_FILE = BASE_DIR / "state.json"
DEALS_FILE = BASE_DIR / "deals.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Hintaesimerkkejä: "79,20 €", "102 €", "1 234,50 €", "79.20 EUR"
PRICE_PATTERN = re.compile(
    r"(\d[\d\s\u00a0]*?(?:[.,]\d{1,2})?)\s*(?:€|eur\b)",
    re.IGNORECASE,
)
UNIT_PRICE_HINT_RE = re.compile(
    r"(?:/\s*(?:l|ml|dl|cl|kg|g|mg|kpl|m|cm|100\s*ml|100\s*g)\b|yksikköhinta|kpl-hinta|unit\s*price)",
    re.IGNORECASE,
)

COOKIE_ACCEPT_SELECTORS = [
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "#CybotCookiebotDialogBodyButtonAccept",
    "#onetrust-accept-btn-handler",
    "button[data-testid='uc-accept-all-button']",
    "button:has-text('Hyväksy kaikki')",
    "button:has-text('Hyväksy evästeet')",
    "button:has-text('Salli kaikki')",
    "button:has-text('Accept all')",
    "button:has-text('Allow all')",
]


@dataclass
class PriceInfo:
    current_price: float | None
    compare_price: float | None
    source: str
    store: str = ""
    resolved_url: str = ""
    http_status: int | None = None
    page_title: str = ""
    body_snippet: str = ""


def extract_store_from_url(url: str) -> str:
    """Päättelee kaupan nimen URL-osoitteen verkkotunnuksesta."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return ""
    if not host:
        return ""
    if host.startswith("www."):
        host = host[4:]
    label = host.split(".")[0]
    return label.capitalize() if label else ""


def _normalize_tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9äöå]+", text.lower()) if t]


def _match_score(query: str, title: str) -> float:
    q_tokens = _normalize_tokens(query)
    if not q_tokens:
        return 0.0
    t_text = title.lower()
    t_tokens = set(_normalize_tokens(title))
    hits = sum(1 for qt in q_tokens if qt in t_tokens or qt in t_text)
    return hits / len(q_tokens)


def parse_price_number(raw: Any) -> float | None:
    """Muuntaa tekstimuotoisen tai numeerisen hinnan liukuluvuksi."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if val > 0 else None

    text = str(raw).strip()
    if not text:
        return None

    cleaned = re.sub(r"[^\d.,]", "", text.replace("\u00a0", "").replace(" ", ""))
    if not cleaned:
        return None

    # Jos sekä piste että pilkku esiintyvät, viimeinen toimii desimaalierottimena.
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")

    try:
        val = float(cleaned)
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def extract_prices_from_text(text: str) -> list[float]:
    """Poimii kaikki hintaluvut annetusta tekstistä, suodattaen yksikköhinnat pois."""
    if not text or UNIT_PRICE_HINT_RE.search(text):
        return []
    prices: list[float] = []
    for match in PRICE_PATTERN.finditer(text):
        val = parse_price_number(match.group(1))
        if val is not None:
            prices.append(val)
    return prices


def _iter_jsonld_nodes(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _iter_jsonld_nodes(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_jsonld_nodes(item)


def extract_from_jsonld(page: Page) -> tuple[float | None, float | None]:
    """Hakee nykyisen hinnan ja mahdollisen vertailuhinnan sivun JSON-LD-datasta."""
    scripts = page.locator('script[type="application/ld+json"]').all_inner_texts()
    current_price: float | None = None
    compare_price: float | None = None

    for raw in scripts:
        raw = raw.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        for node in _iter_jsonld_nodes(data):
            node_type = str(node.get("@type", "")).lower()
            if "product" in node_type and "offers" in node:
                offers = node["offers"]
                offer_list = offers if isinstance(offers, list) else [offers]
                for offer in offer_list:
                    if not isinstance(offer, dict):
                        continue
                    currency = str(offer.get("priceCurrency", "")).upper()
                    if currency and currency != "EUR":
                        continue

                    candidate = (
                        parse_price_number(offer.get("price"))
                        or parse_price_number(offer.get("lowPrice"))
                    )
                    if candidate is not None and current_price is None:
                        current_price = candidate

                    specs = offer.get("priceSpecification")
                    spec_list = specs if isinstance(specs, list) else [specs]
                    for spec in spec_list:
                        if not isinstance(spec, dict):
                            continue
                        ptype = str(spec.get("priceType", "")).lower()
                        if any(k in ptype for k in ("listprice", "srp", "msrp", "strikethrough")):
                            cp = parse_price_number(spec.get("price"))
                            if cp is not None:
                                compare_price = cp

            elif "offer" in node_type and current_price is None:
                currency = str(node.get("priceCurrency", "")).upper()
                if not currency or currency == "EUR":
                    candidate = (
                        parse_price_number(node.get("price"))
                        or parse_price_number(node.get("lowPrice"))
                    )
                    if candidate is not None:
                        current_price = candidate

    if compare_price is not None and current_price is not None and compare_price <= current_price:
        compare_price = None

    return current_price, compare_price


def extract_from_meta(page: Page) -> float | None:
    """Hakee nykyisen hinnan microdata- tai OpenGraph-metatageista."""
    selectors = [
        'meta[itemprop="price"]',
        'meta[property="product:price:amount"]',
        'meta[property="og:price:amount"]',
        '[itemprop="price"][content]',
    ]
    for selector in selectors:
        loc = page.locator(selector).first
        if loc.count() > 0:
            content = loc.get_attribute("content") or loc.inner_text()
            val = parse_price_number(content)
            if val is not None:
                return val
    return None


def extract_from_dom(page: Page, known_current: float | None = None) -> tuple[float | None, float | None]:
    """Hakee nykyisen hinnan ja vertailuhinnan sivun DOM-elementeistä."""
    dom_data = page.evaluate(
        """(knownCurrent) => {
          const unitRe = /(?:\\/\\s*(?:l|ml|dl|cl|kg|g|mg|kpl|m|cm|100\\s*ml|100\\s*g)\\b|yksikköhinta|kpl-hinta|unit\\s*price)/i;
          const compareLabelRe = /(?:suositeltu\\s+hinta|suos\\.?\\s*hinta|suositushinta|ovh|normaalihinta|norm\\.?\\s*hinta|alkuperäinen\\s+hinta|vertailuhinta|aikaisempi\\s+hinta|listahinta|ennen)/i;
          const compareAttrRe = /(?:original|regular|compare|reference|list|old|before|rrp|recommended|strike|was-price)/i;
          const priceLineRe = /(\\d[\\d\\s\\u00a0]*?(?:[.,]\\d{1,2})?)\\s*(?:€|eur\\b)/i;

          const parsePrice = (raw) => {
            if (!raw) return null;
            const cleaned = String(raw).replace(/\\u00a0/g, '').replace(/\\s+/g, '').replace(/[^\\d.,]/g, '');
            if (!cleaned) return null;
            let norm = cleaned;
            if (norm.includes(',') && norm.includes('.')) {
              if (norm.lastIndexOf(',') > norm.lastIndexOf('.')) {
                norm = norm.replace(/\\./g, '').replace(',', '.');
              } else {
                norm = norm.replace(/,/g, '');
              }
            } else if (norm.includes(',')) {
              norm = norm.replace(',', '.');
            }
            const val = parseFloat(norm);
            return Number.isFinite(val) && val > 0 ? Math.round(val * 100) / 100 : null;
          };

          const isVisibleOrSrPrice = (el) => {
            if (!el) return false;
            const style = window.getComputedStyle(el);
            return style.display !== 'none' && style.visibility !== 'hidden';
          };

          // 1. Etsi selkeä päätuotteen hintakontti
          const dedicatedSelectors = [
            '[data-testid="test-price"]',
            '[data-testid="product-price"]',
            'section[aria-label*="Tuotetiedot"]',
            'main',
          ];

          let scope = null;
          for (const sel of dedicatedSelectors) {
            const el = document.querySelector(sel);
            if (el && priceLineRe.test(el.innerText || '')) {
              scope = el;
              break;
            }
          }

          // Jos päätuotesektio löytyi (esim. main), rajataan lähemmäs h1-otsikkoa jotta suosituskortit jäävät ulkopuolelle
          const h1 = document.querySelector('h1');
          if ((!scope || scope.tagName === 'MAIN') && h1) {
            let cur = h1.parentElement;
            for (let i = 0; i < 6 && cur; i++) {
              const txt = cur.innerText || '';
              if (priceLineRe.test(txt)) {
                scope = cur;
                break;
              }
              cur = cur.parentElement;
            }
          }
          if (!scope) scope = document.body;

          // 2. Tarkista ensisijaisesti selkeät myyntihinnan testid-kentät
          let currentPrice = knownCurrent;
          const finalEl = scope.querySelector('[data-testid="final-price"], [data-testid="current-price"], [itemprop="price"]');
          if (currentPrice === null && finalEl) {
            const contentAttr = finalEl.getAttribute('content');
            currentPrice = parsePrice(contentAttr) || parsePrice(finalEl.innerText);
          }

          // 3. Kerää hinta-alkiot rajatusta kontista
          const leafNodes = [];
          const walker = document.createTreeWalker(scope, NodeFilter.SHOW_ELEMENT);
          let node;
          while ((node = walker.nextNode())) {
            const tag = node.tagName.toLowerCase();
            if (['script', 'style', 'noscript', 'svg'].includes(tag)) continue;
            if (!isVisibleOrSrPrice(node)) continue;
            const txt = (node.innerText || '').trim();
            if (!txt || txt.length > 120) continue;
            if (!priceLineRe.test(txt)) continue;
            if (unitRe.test(txt)) continue;
            const cls = (typeof node.className === 'string' ? node.className : '') + ' ' + (node.getAttribute('data-testid') || '');
            if (/unit[-_]?price/i.test(cls)) continue;
            leafNodes.push(node);
          }

          const compareCandidates = [];
          const currentCandidates = [];

          for (const el of leafNodes) {
            const tag = el.tagName.toLowerCase();
            const txt = (el.innerText || '').trim();
            const clsAndTestid = (typeof el.className === 'string' ? el.className : '') + ' ' + (el.getAttribute('data-testid') || '') + ' ' + (el.getAttribute('aria-label') || '');
            const style = window.getComputedStyle(el);
            const isStruck = tag === 'del' || tag === 's' || tag === 'strike' || style.textDecorationLine.includes('line-through');

            const matches = [...txt.matchAll(/(\\d[\\d\\s\\u00a0]*?(?:[.,]\\d{1,2})?)\\s*(?:€|eur\\b)/gi)];
            if (matches.length === 0) continue;

            if (matches.length > 1 && el.children.length > 0) continue;

            const priceVal = parsePrice(matches[0][1]);
            if (priceVal === null) continue;

            const isCompare = isStruck || compareLabelRe.test(txt) || compareAttrRe.test(clsAndTestid);
            if (isCompare) {
              compareCandidates.push(priceVal);
            } else {
              currentCandidates.push(priceVal);
            }
          }

          if (currentPrice === null && currentCandidates.length > 0) {
            currentPrice = currentCandidates[0];
          }

          let comparePrice = null;
          const validCompares = compareCandidates.filter(c => currentPrice === null || c > currentPrice);
          if (validCompares.length > 0) {
            comparePrice = validCompares[0];
          }

          return { currentPrice, comparePrice };
        }""",
        known_current,
    )

    current_price = parse_price_number(dom_data.get("currentPrice"))
    compare_price = parse_price_number(dom_data.get("comparePrice"))
    if compare_price is not None and current_price is not None and compare_price <= current_price:
        compare_price = None
    return current_price, compare_price


def accept_cookies_if_present(page: Page) -> bool:
    """Yrittää hyväksyä yleisimmät evästeikkunat (Cookiebot, OneTrust, Usercentrics jne.)."""
    for selector in COOKIE_ACCEPT_SELECTORS:
        try:
            btn = page.locator(selector).first
            if btn.count() > 0 and btn.is_visible(timeout=400):
                btn.click(timeout=1500)
                page.wait_for_timeout(500)
                return True
        except Exception:
            continue

    # Usercentrics voi olla shadow DOM:n sisällä
    try:
        clicked = page.evaluate(
            """() => {
              const uc = document.querySelector('#usercentrics-root');
              if (uc && uc.shadowRoot) {
                const btns = Array.from(uc.shadowRoot.querySelectorAll('button'));
                const target = btns.find(b => /hyväksy kaikki|salli kaikki|accept all/i.test(b.innerText || ''));
                if (target) {
                  target.click();
                  return true;
                }
              }
              return false;
            }"""
        )
        if clicked:
            page.wait_for_timeout(500)
            return True
    except Exception:
        pass

    return False


def wait_for_price_content(page: Page, timeout_ms: int = 15000) -> None:
    """Odottaa, että sivulle ilmestyy JSON-LD-hinta, hintametadata tai hintateksti (esim. 'Hinta' / '€')."""
    try:
        page.wait_for_function(
            """() => {
              const ld = Array.from(document.querySelectorAll('script[type="application/ld+json"]'))
                .some(s => /"price"/i.test(s.textContent || ''));
              if (ld) return true;

              const testPrice = document.querySelector('[data-testid="final-price"], [data-testid="test-price"], [itemprop="price"]');
              if (testPrice && (/\\d/.test(testPrice.innerText || '') || testPrice.getAttribute('content'))) {
                return true;
              }

              const metaPrice = document.querySelector('meta[itemprop="price"], meta[property="product:price:amount"], meta[property="og:price:amount"]');
              if (metaPrice && metaPrice.getAttribute('content')) return true;

              const bodyText = document.body ? document.body.innerText : '';
              return /\\d[\\d\\s\\u00a0]*(?:[.,]\\d{1,2})?\\s*€/.test(bodyText);
            }""",
            timeout=timeout_ms,
        )
    except Exception:
        pass


def fetch_product_price(page: Page, url: str) -> PriceInfo:
    """Lataa tuotesivun Playwrightilla ja lukee hinnan sekä mahdollisen vertailuhinnan."""
    response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
    http_status = response.status if response else None

    accept_cookies_if_present(page)
    wait_for_price_content(page, timeout_ms=15000)

    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:
        page.wait_for_timeout(1500)

    accept_cookies_if_present(page)

    jsonld_current, jsonld_compare = extract_from_jsonld(page)
    source = "JSON-LD" if jsonld_current is not None else "DOM"

    current_price = jsonld_current
    dom_current, dom_compare = extract_from_dom(page, known_current=current_price)

    if current_price is None and dom_current is not None:
        current_price = dom_current
        source = "DOM"

    if current_price is None:
        meta_current = extract_from_meta(page)
        if meta_current is not None:
            current_price = meta_current
            source = "Meta/Microdata"

    compare_price = jsonld_compare or dom_compare
    if compare_price is not None and current_price is not None and compare_price <= current_price:
        compare_price = None

    page_title = ""
    body_snippet = ""
    if current_price is None:
        try:
            page_title = page.title()
            body_snippet = (page.inner_text("body") or "").strip().replace("\n", " ")[:220]
        except Exception:
            pass

    return PriceInfo(
        current_price=current_price,
        compare_price=compare_price,
        source=source,
        store=extract_store_from_url(url),
        resolved_url=url,
        http_status=http_status,
        page_title=page_title,
        body_snippet=body_snippet,
    )


def search_hintaopas(context: BrowserContext, query: str) -> PriceInfo | None:
    """Hakee tuotteen Hintaopas.fi-palvelusta ja palauttaa halvimman Suomeen toimittavan tarjouksen."""
    search_url = f"https://hintaopas.fi/search?search={quote_plus(query)}"
    page = context.new_page()
    try:
        resp = page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
        status = resp.status if resp else None
        if status and status >= 400:
            print(f"  [Hintaopas] Haku estetty tai epäonnistui (HTTP {status}).")
            return None
        accept_cookies_if_present(page)
        page.wait_for_timeout(2500)

        title = page.title()
        if "pieni hetki" in title.lower() or "cloudflare" in title.lower():
            print("  [Hintaopas] Turvatarkistus esti automaattisen haun.")
            return None

        # Kerää ehdokkaat ensisijaisesti ItemList JSON-LD:stä
        candidates: list[dict[str, Any]] = []
        for raw in page.locator('script[type="application/ld+json"]').all_inner_texts():
            try:
                data = json.loads(raw.strip())
            except json.JSONDecodeError:
                continue
            for node in _iter_jsonld_nodes(data):
                if str(node.get("@type", "")).lower() == "itemlist":
                    for item_wrap in node.get("itemListElement", []):
                        item = item_wrap.get("item", item_wrap) if isinstance(item_wrap, dict) else None
                        if not isinstance(item, dict):
                            continue
                        item_name = str(item.get("name", "")).strip()
                        item_url = str(item.get("url") or item.get("@id") or "").split("#")[0].strip()
                        if not item_name or not item_url:
                            continue
                        offers = item.get("offers")
                        offer_price = None
                        if isinstance(offers, dict):
                            offer_price = parse_price_number(offers.get("price") or offers.get("lowPrice"))
                        candidates.append(
                            {
                                "name": item_name,
                                "url": item_url,
                                "price": offer_price,
                                "score": _match_score(query, item_name),
                            }
                        )

        # Fallback: poimi suoraan hakutulosten tuotelinkeistä
        if not candidates:
            raw_links = page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href*="product.php?p="]'))
                  .map(a => ({
                    name: (a.innerText || '').trim(),
                    url: a.href.split('#')[0]
                  }))
                  .filter(x => x.name && x.url)"""
            )
            for link in raw_links:
                candidates.append(
                    {
                        "name": link["name"],
                        "url": link["url"],
                        "price": None,
                        "score": _match_score(query, link["name"]),
                    }
                )

        matching = [c for c in candidates if c["score"] >= 0.5]
        if not matching:
            print("  [Hintaopas] Hakusanalla ei löytynyt osuvia tuotteita.")
            return None

        # Suositaan varastossa olevia (hinta tiedossa), parasta osumaa ja halvinta hintaa
        matching.sort(
            key=lambda c: (
                0 if c["price"] is not None else 1,
                -c["score"],
                c["price"] if c["price"] is not None else 999999.0,
            )
        )
        best = matching[0]
        product_url = best["url"]

        page.wait_for_timeout(1200)
        prod_resp = page.goto(product_url, wait_until="domcontentloaded", timeout=45000)
        prod_status = prod_resp.status if prod_resp else None
        if prod_status and prod_status >= 400:
            if best["price"] is not None:
                return PriceInfo(
                    current_price=best["price"],
                    compare_price=None,
                    source="Hintaopas",
                    store="Hintaopas",
                    resolved_url=product_url,
                    http_status=prod_status,
                )
            print(f"  [Hintaopas] Tuotesivun avaus estetty (HTTP {prod_status}).")
            return None
        accept_cookies_if_present(page)
        page.wait_for_timeout(2500)

        offer_rows = page.evaluate(
            """() => {
              const rows = [];
              const links = Array.from(document.querySelectorAll('a[href*="/go-to-shop/"]'));
              for (const a of links) {
                const text = (a.innerText || '').replace(/\\s+/g, ' ').trim();
                let parentText = '';
                let cur = a.parentElement;
                for (let i = 0; i < 3 && cur; i++) {
                  const t = (cur.innerText || '').replace(/\\s+/g, ' ').trim();
                  if (t.length > text.length && t.length < 320) {
                    parentText = t;
                    break;
                  }
                  cur = cur.parentElement;
                }
                rows.push({ href: a.href, text, parentText });
              }
              return rows;
            }"""
        )

        parsed_offers: list[tuple[float, float | None, str]] = []
        for row in offer_rows:
            row_prices = extract_prices_from_text(row.get("text", ""))
            if not row_prices:
                continue
            offer_price = row_prices[0]

            # Kaupan nimi on linkkitekstin ensimmäinen pilkulla erotettu osa (esim. "Boozt, ...")
            first_part = row.get("text", "").split(",")[0].strip()
            store_name = first_part if first_part and "€" not in first_part and len(first_part) <= 45 else "Hintaopas"

            # Etsi mahdollinen yliviivattu / edeltävä vertailuhinta samasta rivikontista
            compare_price = None
            parent_prices = extract_prices_from_text(row.get("parentText", ""))
            higher = [p for p in parent_prices if p > offer_price + 0.01]
            if higher:
                compare_price = higher[0]

            parsed_offers.append((offer_price, compare_price, store_name))

        if parsed_offers:
            parsed_offers.sort(key=lambda x: x[0])
            cheapest_price, cheapest_compare, store_name = parsed_offers[0]
            return PriceInfo(
                current_price=cheapest_price,
                compare_price=cheapest_compare,
                source="Hintaopas",
                store=store_name,
                resolved_url=product_url,
                http_status=prod_status,
            )

        # Fallback: tuotteen JSON-LD AggregateOffer (jos kauppalinkkejä ei jäsennetty)
        jsonld_current, jsonld_compare = extract_from_jsonld(page)
        if jsonld_current is not None:
            return PriceInfo(
                current_price=jsonld_current,
                compare_price=jsonld_compare,
                source="Hintaopas",
                store="Hintaopas",
                resolved_url=product_url,
                http_status=prod_status,
            )

        print(f"  [Hintaopas] Tuote löytyi ({best['name']}), mutta aktiivisia hintatarjouksia ei ollut varastossa.")
        return None
    except Exception as exc:
        print(f"  [Hintaopas] Haku epäonnistui: {exc}")
        return None
    finally:
        page.close()


def search_spot_a_shop(context: BrowserContext, query: str) -> PriceInfo | None:
    """Hakee muotituotteen Spot-A-Shopista (ohitetaan siististi, jos palvelu ei ole aktiivinen)."""
    search_url = f"https://www.spot-a-shop.fi/search?q={quote_plus(query)}"
    page = context.new_page()
    try:
        resp = page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
        status = resp.status if resp else None
        if status and status >= 400:
            return None
        accept_cookies_if_present(page)
        page.wait_for_timeout(2000)

        body_lower = (page.inner_text("body") or "").lower()
        if "osta tämä verkko-osoite" in body_lower or "seo.domains" in body_lower:
            print("  [Spot-A-Shop] Verkkotunnus ei ole aktiivisessa kauppahakukäytössä – ohitetaan.")
            return None

        cards = page.evaluate(
            """() => Array.from(document.querySelectorAll('article, [class*="product" i]'))
              .map(el => ({
                text: (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 260),
                href: (el.querySelector('a') || {}).href || ''
              }))
              .filter(c => c.href && /€/.test(c.text))
              .slice(0, 25)"""
        )

        best_offer: tuple[float, float | None, str, str] | None = None
        for card in cards:
            if _match_score(query, card["text"]) < 0.5:
                continue
            prices = extract_prices_from_text(card["text"])
            if not prices:
                continue
            current = min(prices)
            higher = [p for p in prices if p > current + 0.01]
            compare = max(higher) if higher else None
            if best_offer is None or current < best_offer[0]:
                best_offer = (current, compare, "Spot-A-Shop", card["href"])

        if best_offer:
            return PriceInfo(
                current_price=best_offer[0],
                compare_price=best_offer[1],
                source="Spot-A-Shop",
                store=best_offer[2],
                resolved_url=best_offer[3],
                http_status=status,
            )
        return None
    except Exception as exc:
        print(f"  [Spot-A-Shop] Haku epäonnistui: {exc}")
        return None
    finally:
        page.close()


def search_hinta_fi(context: BrowserContext, query: str) -> PriceInfo | None:
    """Toissijainen haku Hinta.fi-palvelusta suomalaisille verkkokaupoille."""
    search_url = f"https://hinta.fi/haku?q={quote_plus(query)}"
    page = context.new_page()
    try:
        resp = page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
        status = resp.status if resp else None
        if status and status >= 400:
            return None
        accept_cookies_if_present(page)
        page.wait_for_timeout(1500)

        rows = page.evaluate(
            """() => Array.from(document.querySelectorAll('tr, li, article'))
              .map(el => ({
                text: (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 220),
                href: (el.querySelector('a[href*="/"]')?.href) || ''
              }))
              .filter(r => r.href && /€/.test(r.text))
              .slice(0, 20)"""
        )
        best: tuple[float, str] | None = None
        for row in rows:
            if _match_score(query, row["text"]) < 0.5:
                continue
            prices = extract_prices_from_text(row["text"])
            if not prices:
                continue
            price_val = prices[0]
            if best is None or price_val < best[0]:
                best = (price_val, row["href"])

        if best:
            return PriceInfo(
                current_price=best[0],
                compare_price=None,
                source="Hinta.fi",
                store="Hinta.fi",
                resolved_url=best[1],
                http_status=status,
            )
        return None
    except Exception:
        return None
    finally:
        page.close()


def fetch_price_by_search(context: BrowserContext, query: str) -> PriceInfo:
    """Etsii tuotteen hakusanalla Suomeen toimittavista kaupoista ja valitsee halvimman tarjouksen."""
    results: list[PriceInfo] = []

    for finder in (search_hintaopas, search_spot_a_shop, search_hinta_fi):
        info = finder(context, query)
        if info is not None and info.current_price is not None:
            results.append(info)

    if results:
        results.sort(key=lambda r: r.current_price if r.current_price is not None else 999999.0)
        return results[0]

    return PriceInfo(
        current_price=None,
        compare_price=None,
        source="Hakusanahaku",
        store="",
        resolved_url=f"https://hintaopas.fi/search?search={quote_plus(query)}",
    )


def format_eur(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.2f} €".replace(".", ",")


def calculate_discount_percent(current_price: float | None, compare_price: float | None) -> float | None:
    if current_price is None or compare_price is None or compare_price <= current_price:
        return None
    return ((compare_price - current_price) / compare_price) * 100.0


def build_alert_message(
    product: dict[str, Any],
    price_info: PriceInfo,
    discount_percent: float | None,
) -> str:
    name = product["name"]
    url = price_info.resolved_url or product.get("url", "")
    target_price = parse_price_number(product.get("target_price"))
    target_discount = product.get("target_discount_percent")

    lines = [
        "Hintavahti: Hintahälytys!",
        "",
        f"Tuote: {name}",
        f"Nykyinen hinta: {format_eur(price_info.current_price)}",
    ]

    if price_info.store:
        lines.append(f"Kauppa: {price_info.store}")

    if price_info.compare_price is not None and discount_percent is not None:
        lines.append(
            f"Vertailuhinta: {format_eur(price_info.compare_price)} (-{discount_percent:.1f} %)".replace(".", ",")
        )

    targets: list[str] = []
    if target_price is not None:
        targets.append(f"tavoitehinta <= {format_eur(target_price)}")
    if target_discount is not None:
        targets.append(f"vaadittu alennus >= {target_discount} %")
    if targets:
        lines.append(f"Ehto: {', '.join(targets)}")

    if url:
        lines.append(f"Linkki: {url}")
    return "\n".join(lines)


def send_telegram_alert(message: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("  [Telegram] Tunnukset puuttuvat (.env / Secrets) – viestiä ei lähetetty.")
        return False

    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = requests.post(
            api_url,
            json={"chat_id": chat_id, "text": message},
            timeout=20,
        )
        resp.raise_for_status()
        print("  [Telegram] Ilmoitus lähetetty.")
        return True
    except requests.RequestException as exc:
        print(f"  [Telegram] Virhe lähetyksessä: {exc}")
        return False


def send_email_alert(subject: str, body: str) -> bool:
    smtp_server = os.getenv("SMTP_SERVER", "").strip()
    smtp_port_raw = os.getenv("SMTP_PORT", "587").strip()
    sender = os.getenv("EMAIL_SENDER", "").strip()
    password = os.getenv("EMAIL_PASSWORD", "").strip()
    receiver = os.getenv("EMAIL_RECEIVER", "").strip()

    if not all([smtp_server, smtp_port_raw, sender, password, receiver]):
        print("  [Sähköposti] SMTP-tunnukset puuttuvat (.env / Secrets) – sähköpostia ei lähetetty.")
        return False

    try:
        smtp_port = int(smtp_port_raw)
    except ValueError:
        print(f"  [Sähköposti] Virheellinen SMTP_PORT: {smtp_port_raw}")
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = receiver
    msg.set_content(body)

    try:
        with smtplib.SMTP(smtp_server, smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(sender, password)
            server.send_message(msg)
        print("  [Sähköposti] Ilmoitus lähetetty.")
        return True
    except Exception as exc:
        print(f"  [Sähköposti] Virhe lähetyksessä: {exc}")
        return False


def load_json_file(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json_file(path: Path, data: Any) -> None:
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def evaluate_condition(
    product: dict[str, Any],
    current_price: float,
    discount_percent: float | None,
) -> bool:
    target_price = parse_price_number(product.get("target_price"))
    target_discount_raw = product.get("target_discount_percent")
    target_discount = float(target_discount_raw) if target_discount_raw is not None else None

    price_met = target_price is not None and current_price <= target_price + 1e-9
    discount_met = (
        target_discount is not None
        and discount_percent is not None
        and discount_percent >= target_discount - 1e-9
    )
    return price_met or discount_met


def current_timestamp_iso() -> str:
    """Palauttaa nykyisen ajan ISO-8601-muodossa Suomen aikavyöhykkeessä."""
    try:
        return datetime.now(ZoneInfo("Europe/Helsinki")).isoformat(timespec="seconds")
    except ZoneInfoNotFoundError:
        return datetime.now().astimezone().isoformat(timespec="seconds")


def get_product_key(product: dict[str, Any]) -> str:
    url = str(product.get("url") or "").strip()
    if url:
        return url
    search_query = str(product.get("search_query") or "").strip()
    if search_query:
        return f"search:{search_query}"
    return ""


def run(dry_run: bool = False) -> int:
    load_dotenv(BASE_DIR / ".env")

    products = load_json_file(PRODUCTS_FILE, [])
    if not isinstance(products, list):
        products = []

    existing_deals = load_json_file(DEALS_FILE, [])
    if not isinstance(existing_deals, list):
        existing_deals = []
    original_deals = json.dumps(existing_deals, sort_keys=True, ensure_ascii=False)
    existing_deals_by_key: dict[str, dict[str, Any]] = {}
    for d in existing_deals:
        if not isinstance(d, dict):
            continue
        key = str(d.get("source_key") or d.get("url") or "").strip()
        if key:
            existing_deals_by_key[key] = d

    if not products:
        print("products.json on tyhjä tai puuttuu.")
        if not dry_run and existing_deals:
            save_json_file(DEALS_FILE, [])
            print("deals.json tyhjennetty.")
        return 0

    state = load_json_file(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}

    original_state = json.dumps(state, sort_keys=True, ensure_ascii=False)
    new_deals: list[dict[str, Any]] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            locale="fi-FI",
            timezone_id="Europe/Helsinki",
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 800},
            extra_http_headers={
                "Accept-Language": "fi-FI,fi;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
        )

        for product in products:
            name = product.get("name", "Nimetön tuote")
            url = str(product.get("url") or "").strip()
            search_query = str(product.get("search_query") or "").strip()
            product_key = get_product_key(product)

            if not product_key:
                print(f"[VAROITUS] Tuotteelta '{name}' puuttuu URL ja hakusana – ohitetaan.")
                continue

            print(f"\nTarkistetaan: {name}")
            if url:
                print(f"  URL: {url}")
                page = context.new_page()
                try:
                    price_info = fetch_product_price(page, url)
                except Exception as exc:
                    print(f"  [VAROITUS] Sivun luku epäonnistui: {exc} – jatketaan seuraavaan tuotteeseen.")
                    if product_key in existing_deals_by_key:
                        new_deals.append(existing_deals_by_key[product_key])
                    continue
                finally:
                    page.close()
            else:
                print(f"  Hakusana: {search_query}")
                try:
                    price_info = fetch_price_by_search(context, search_query)
                except Exception as exc:
                    print(f"  [VAROITUS] Hakusanahaku epäonnistui: {exc} – jatketaan seuraavaan tuotteeseen.")
                    if product_key in existing_deals_by_key:
                        new_deals.append(existing_deals_by_key[product_key])
                    continue

            if price_info.current_price is None:
                if url:
                    print(
                        f"  [VAROITUS] Nykyistä hintaa ei saatu luettua "
                        f"(HTTP {price_info.http_status}, otsikko: '{price_info.page_title}'). "
                        f"Jatketaan seuraavaan tuotteeseen."
                    )
                    if price_info.body_snippet:
                        print(f"  [VAROITUS] Sivun tekstiä: {price_info.body_snippet}")
                else:
                    print(
                        f"  [VAROITUS] Hakusanalla '{search_query}' ei löytynyt aktiivista hintaa "
                        f"Suomeen toimittavista kaupoista. Jatketaan seuraavaan tuotteeseen."
                    )
                if product_key in existing_deals_by_key:
                    new_deals.append(existing_deals_by_key[product_key])
                continue

            discount_percent = calculate_discount_percent(
                price_info.current_price,
                price_info.compare_price,
            )

            compare_str = format_eur(price_info.compare_price)
            discount_str = (
                f"{discount_percent:.1f} %".replace(".", ",")
                if discount_percent is not None
                else "-"
            )
            store_info = f" | Kauppa: {price_info.store}" if price_info.store else ""
            print(
                f"  Lähde: {price_info.source}{store_info} | "
                f"Nykyinen hinta: {format_eur(price_info.current_price)} | "
                f"Vertailuhinta: {compare_str} | "
                f"Alennus: {discount_str}"
            )

            condition_met = evaluate_condition(
                product,
                price_info.current_price,
                discount_percent,
            )
            prev_entry = state.get(product_key)
            prev_alerted_price = (
                parse_price_number(prev_entry.get("last_alerted_price"))
                if isinstance(prev_entry, dict)
                else parse_price_number(prev_entry)
            )
            deal_url = price_info.resolved_url or url

            if condition_met:
                deal_entry: dict[str, Any] = {
                    "name": name,
                    "store": price_info.store or extract_store_from_url(deal_url),
                    "url": deal_url,
                    "current_price": round(price_info.current_price, 2),
                    "compare_price": (
                        round(price_info.compare_price, 2)
                        if price_info.compare_price is not None
                        else None
                    ),
                    "discount_percent": (
                        round(discount_percent, 1)
                        if discount_percent is not None
                        else None
                    ),
                    "checked_at": current_timestamp_iso(),
                }
                if search_query:
                    deal_entry["source_key"] = product_key
                    deal_entry["search_query"] = search_query
                new_deals.append(deal_entry)

                should_notify = (
                    prev_alerted_price is None
                    or price_info.current_price < prev_alerted_price - 1e-6
                )
                if should_notify:
                    message = build_alert_message(product, price_info, discount_percent)
                    subject = f"Hintavahti: {name} nyt {format_eur(price_info.current_price)}"
                    print("  -> Ehto täyttyi! Lähetetään ilmoitukset...")
                    if dry_run:
                        print("  [Dry-run] Ilmoitusta ei lähetetty eikä state.jsonia muutettu.")
                        print("  --- Viesti ---\n" + message + "\n  --------------")
                    else:
                        tg_ok = send_telegram_alert(message)
                        email_ok = send_email_alert(subject, message)
                        if tg_ok or email_ok:
                            state[product_key] = {
                                "name": name,
                                "last_alerted_price": round(price_info.current_price, 2),
                            }
                else:
                    print(
                        f"  -> Ehto täyttyy, mutta hälytys on jo lähetetty hinnalla "
                        f"{format_eur(prev_alerted_price)}."
                    )
            else:
                print("  -> Ehto ei täyty.")
                if not dry_run and product_key in state:
                    del state[product_key]
                    print("  -> Tila nollattu (hinta nousi takaisin yli rajan).")

        browser.close()

    if not dry_run:
        updated_state = json.dumps(state, sort_keys=True, ensure_ascii=False)
        if updated_state != original_state:
            save_json_file(STATE_FILE, state)
            print("\nstate.json päivitetty.")
        else:
            print("\nstate.json ei muuttunut.")

        updated_deals = json.dumps(new_deals, sort_keys=True, ensure_ascii=False)
        if updated_deals != original_deals:
            save_json_file(DEALS_FILE, new_deals)
            print(f"deals.json päivitetty ({len(new_deals)} tarjousta).")
        else:
            print("deals.json ei muuttunut.")

    # Palautetaan aina 0 yksittäisten tuotteiden lukuvirheidenkin jälkeen,
    # jotta state.json tallentuu ja GitHub Actions -ajo pysyy vihreänä.
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Hintavahti – kosmetiikkatuotteiden hintaseuranta")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Tarkista hinnat lähettämättä ilmoituksia tai muuttamatta state.json-tiedostoa.",
    )
    args = parser.parse_args()
    sys.exit(run(dry_run=args.dry_run))


if __name__ == "__main__":
    main()
