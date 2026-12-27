# Hintavahti

Automaattinen kosmetiikkatuotteiden hintaseuranta Playwrightilla, Telegramilla, sähköpostilla ja GitHub Actions -ajastuksella.

## Tuotteiden lisääminen ja poistaminen (`products.json`)

Voit lisätä, muokata ja poistaa seurattavia tuotteita suoraan GitHubin web-käyttöliittymässä avaamalla tiedoston [`products.json`](products.json) ja klikkaamalla kynäkuvaketta (*Edit this file*).

Jokaisella tuotteella on nimi (`name`), URL-osoite (`url`) sekä joko:
- **`target_discount_percent`**: vaadittu alennusprosentti normaalihinnasta / vertailuhinnasta (esim. `40` tarkoittaa vähintään 40 % alennusta), **TAI**
- **`target_price`**: tavoitehinta euroina (esim. `49.90`).

Halutessasi voit myös määritellä molemmat samaan tuotteeseen – ilmoitus lähetetään, kun jompikumpi ehto täyttyy.

### Esimerkki

```json
[
  {
    "name": "Tuotteen nimi (alennusprosentilla)",
    "url": "https://esimerkki.fi/tuote-1",
    "target_discount_percent": 40
  },
  {
    "name": "Tuotteen nimi (eurohinnalla)",
    "url": "https://esimerkki.fi/tuote-2",
    "target_price": 45.0
  }
]
```

**Muistilista JSON-muotoon:**
- Lisää pilkku `,` jokaisen tuotteen `}`-sulkeen perään paitsi viimeisen tuotteen jälkeen.
- Poista tuote poistamalla sen `{ ... }` -lohko kokonaisuudessaan (ja ylimääräinen pilkku edellisen tuotteen perästä, jos poistit viimeisen).
- Tallenna muutokset klikkaamalla **Commit changes...**.

## Pilviajastus (GitHub Actions)

Työnkulku `.github/workflows/price_check.yml` tarkistaa hinnat automaattisesti kerran tunnissa (sekä manuaalisesti *Actions* → *Hintavahti* → *Run workflow*).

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
