# Hintavahti

Automaattinen kosmetiikkatuotteiden hintaseuranta Playwrightilla, Telegramilla, sähköpostilla, GitHub Actions -ajastuksella ja GitHub Pages -verkkosivukäyttöliittymällä.

## Verkkosivukäyttöliittymän (GitHub Pages) käyttöönotto

Projekti sisältää suoraan selaimessa toimivan käyttöliittymän (`index.html`, `style.css`, `app.js`), jossa näet aktiiviset tarjoukset (`deals.json`) ja voit lisätä, muokata sekä poistaa seurattavia tuotteita (`products.json`).

### 1. Ota GitHub Pages käyttöön
1. Avaa GitHubissa repositorion **Settings → Pages**.
2. Valitse **Build and deployment → Source**: **Deploy from a branch**.
3. Valitse haaraksi **main** ja kansioksi **/ (root)**, ja klikkaa **Save**.
4. Sivusto julkaistaan hetken kuluttua GitHub Pages -osoitteeseesi (esim. `https://jmyllyka.github.io/hintavahti/` tai yksityisen repositorion GitHub Pages -URL:iin).

### 2. Luo GitHub Personal Access Token (yksityistä repositoriota varten)
Koska `jmyllyka/hintavahti` on yksityinen repositorio, selainkäyttöliittymä lukee ja päivittää JSON-tiedostoja GitHub REST API:n kautta henkilökohtaisella tokenilla.

1. Avaa GitHubissa oma profiilisi oikeasta yläkulmasta → **Settings → Developer settings → Personal access tokens → Fine-grained tokens**.
2. Klikkaa **Generate new token** ja anna sille nimi (esim. `Hintavahti Web UI`).
3. Valitse **Repository access → Only select repositories** ja valitse `jmyllyka/hintavahti`.
4. Avaa **Permissions → Repository permissions** ja aseta:
   - **Contents**: **Read and write**
5. Klikkaa **Generate token** ja kopioi luotu avain (`github_pat_...`).
6. Avaa Hintavahti-verkkosivu, klikkaa **Asetukset / GitHub-avain**, liitä token ja tallenna. Avain tallennetaan vain omaan selaimeesi (`localStorage`).

## Tuotteiden hallinta (`products.json`)

Voit hallita tuotteita joko suoraan Hintavahti-verkkosivun kautta tai muokkaamalla [`products.json`](products.json)-tiedostoa GitHubin web-käyttöliittymässä (*Edit this file*).

Jokaisella tuotteella on nimi (`name`), joko suora URL-osoite (`url`) TAI hakusana (`search_query`, joka hakee tuotetta Suomeen toimittavista kaupoista), sekä joko:
- **`target_discount_percent`**: vaadittu alennusprosentti normaalihinnasta / vertailuhinnasta (esim. `40` tarkoittaa vähintään 40 % alennusta), **TAI**
- **`target_price`**: tavoitehinta euroina (esim. `49.90`).

### Esimerkki

```json
[
  {
    "name": "Tuotteen nimi (alennusprosentilla)",
    "url": "https://esimerkki.fi/tuote-1",
    "target_discount_percent": 40
  },
  {
    "name": "Tuotteen nimi (hakusanalla)",
    "search_query": "Diesel D-Vider",
    "target_discount_percent": 40
  },
  {
    "name": "Tuotteen nimi (eurohinnalla)",
    "url": "https://esimerkki.fi/tuote-2",
    "target_price": 45.0
  }
]
```

## Pilviajastus ja tarjouslista (`deals.json`)

Työnkulku `.github/workflows/price_check.yml` tarkistaa hinnat automaattisesti kerran tunnissa (sekä manuaalisesti *Actions* → *Hintavahti* → *Run workflow*).

- **`deals.json`**: sisältää sillä hetkellä aktiiviset tarjoukset, joiden tavoitehinta tai alennusprosentti täyttyy. Tarjouksen päättyessä tuote poistuu automaattisesti `deals.json`-listalta.
- **`state.json`**: estää saman hälytyksen lähettämisen toistuvasti peräkkäisillä ajokerroilla.

Lisää seuraavat tunnukset GitHub-repositorion asetuksiin (**Settings → Secrets and variables → Actions → New repository secret**):
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `SMTP_SERVER` (esim. `smtp.gmail.com`)
- `SMTP_PORT` (esim. `587`)
- `EMAIL_SENDER`
- `EMAIL_PASSWORD`
- `EMAIL_RECEIVER`

## Paikallinen ajo

1. Kopioi `.env.example` nimelle `.env` ja täytä tunnukset.
2. Asenna riippuvuudet ja Playwrightin Chromium-selain:
   ```powershell
   pip install -r requirements.txt
   playwright install chromium
   ```
3. Aja tarkistus:
   ```powershell
   python checker.py
   ```
