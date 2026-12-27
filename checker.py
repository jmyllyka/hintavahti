import argparse
import json
import os
import re
import smtplib
import sys
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from playwright.sync_api import Page, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
PRODUCTS_FILE = BASE_DIR / "products.json"
STATE_FILE = BASE_DIR / "state.json"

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
COMPARE_LABEL_RE = re.compile(
    r"(?:suositeltu\s+hinta|suos\.?\s*hinta|suositushinta|ovh|normaalihinta|norm\.?\s*hinta|alkuperäinen\s+hinta|vertailuhinta|aikaisempi\s+hinta|listahinta|ennen)",
    re.IGNORECASE,
)


@dataclass
class PriceInfo:
    current_price: float | None
    compare_price: float | None
    source: str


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

                    # Tarkista mahdollinen ListPrice / MSRP hintamäärittely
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
          const compareAttrRe = /(?:original|regular|compare|list|old|before|rrp|recommended|strike|was-price)/i;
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

          // 2. Kerää hinta-alkiot rajatusta kontista
          let currentPrice = knownCurrent;
          const finalEl = scope.querySelector('[data-testid="final-price"], [data-testid="current-price"], [itemprop="price"]');
          if (currentPrice === null && finalEl) {
            const contentAttr = finalEl.getAttribute('content');
            currentPrice = parsePrice(contentAttr) || parsePrice(finalEl.innerText);
          }

          // Jos nykyistä hintaa ei vielä tiedetä, etsi ensimmäinen ei-yksikkö- ja ei-vertailuhinta kontista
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

            // Jos elementissä on useita hintoja (esim. ylätason rivi), ohita se jos lapsielementit jo käsittelevät ne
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

          // Jos knownCurrent oli tiedossa ja löytyi tarkempi hintaelementti, tarkista sen lähinaapurusto vertailuhinnalle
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


def fetch_product_price(page: Page, url: str) -> PriceInfo:
    """Lataa tuotesivun Playwrightilla ja lukee hinnan sekä mahdollisen vertailuhinnan."""
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        # Joillakin kaupoilla on taustaseurantaa, joka pitää verkon aktiivisena
        page.wait_for_timeout(2500)

    jsonld_current, jsonld_compare = extract_from_jsonld(page)
    source = "JSON-LD" if jsonld_current is not None else "DOM"

    current_price = jsonld_current
    if current_price is None:
        meta_current = extract_from_meta(page)
        if meta_current is not None:
            current_price = meta_current
            source = "Meta/Microdata"

    dom_current, dom_compare = extract_from_dom(page, known_current=current_price)
    if current_price is None:
        current_price = dom_current
        source = "DOM"

    compare_price = jsonld_compare or dom_compare
    if compare_price is not None and current_price is not None and compare_price <= current_price:
        compare_price = None

    return PriceInfo(
        current_price=current_price,
        compare_price=compare_price,
        source=source,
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
    url = product["url"]
    target_price = parse_price_number(product.get("target_price"))
    target_discount = product.get("target_discount_percent")

    lines = [
        "Hintavahti: Hintahälytys!",
        "",
        f"Tuote: {name}",
        f"Nykyinen hinta: {format_eur(price_info.current_price)}",
    ]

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


def run(dry_run: bool = False) -> int:
    load_dotenv(BASE_DIR / ".env")

    products = load_json_file(PRODUCTS_FILE, [])
    if not isinstance(products, list) or not products:
        print("products.json on tyhjä tai puuttuu.")
        return 0

    state = load_json_file(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}

    original_state = json.dumps(state, sort_keys=True, ensure_ascii=False)
    had_errors = False

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            locale="fi-FI",
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 800},
        )

        for product in products:
            name = product.get("name", "Nimetön tuote")
            url = product.get("url", "").strip()
            if not url:
                print(f"[OHITETTU] Tuotteelta '{name}' puuttuu URL.")
                continue

            print(f"\nTarkistetaan: {name}")
            print(f"  URL: {url}")

            page = context.new_page()
            try:
                price_info = fetch_product_price(page, url)
            except Exception as exc:
                print(f"  [VIRHE] Sivun luku epäonnistui: {exc}")
                had_errors = True
                continue
            finally:
                page.close()

            if price_info.current_price is None:
                print("  [VIRHE] Nykyistä hintaa ei saatu luettua.")
                had_errors = True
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
            print(
                f"  Lähde: {price_info.source} | "
                f"Nykyinen hinta: {format_eur(price_info.current_price)} | "
                f"Vertailuhinta: {compare_str} | "
                f"Alennus: {discount_str}"
            )

            condition_met = evaluate_condition(
                product,
                price_info.current_price,
                discount_percent,
            )
            prev_entry = state.get(url)
            prev_alerted_price = (
                parse_price_number(prev_entry.get("last_alerted_price"))
                if isinstance(prev_entry, dict)
                else parse_price_number(prev_entry)
            )

            if condition_met:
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
                            state[url] = {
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
                if not dry_run and url in state:
                    # Hinta nousi takaisin rajan yli -> nollataan tila, jotta seuraava lasku hälyttää
                    del state[url]
                    print("  -> Tila nollattu (hinta nousi takaisin yli rajan).")

        browser.close()

    if not dry_run:
        updated_state = json.dumps(state, sort_keys=True, ensure_ascii=False)
        if updated_state != original_state:
            save_json_file(STATE_FILE, state)
            print("\nstate.json päivitetty.")
        else:
            print("\nstate.json ei muuttunut.")

    return 1 if had_errors else 0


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
