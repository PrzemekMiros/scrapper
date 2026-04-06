# Local Lead Scraper (PL)

Scraper do zbierania lokalnych firm i oceny jakości strony WWW pod kampanie redesign/cold outreach.

## Co robi

1. Pobiera firmy z:
   - Google Maps (priorytet, przez Playwright)
   - Panorama Firm
   - PKT.pl
   - Oferteo
2. Dla każdej firmy:
   - próbuje znaleźć email (`mailto`, regex, fallback `kontakt@domena`)
   - analizuje stronę (mobile, SSL, performance, design, SEO)
   - nadaje score 1–10 (im wyżej, tym gorzej i tym lepszy lead)
3. Eksportuje CSV lub JSON z gotową kolumną `personalized_line` do mailingów.

## Instalacja

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

## Użycie

```bash
python scraper.py \
  --location "Warszawa" \
  --industries mechanik budowlanka restauracja prawnik "salon kosmetyczny" lekarz \
  --limit 250 \
  --output output/warszawa_leads.csv
```

### JSON output

```bash
python scraper.py --location "Pruszków" --industries mechanik lekarz --limit 100 --output output/pruszkow.json
```

## Kolumny output

- `name`
- `industry`
- `location`
- `source`
- `website`
- `email`
- `phone`
- `address`
- `reviews`
- `score`
- `issues`
- `auto_audit`
- `personalized_line`

## Scoring (priorytety leadów)

- brak strony: **10**
- brak mobile: **+3**
- brak SSL: **+2**
- wolna strona: **+2**
- przestarzały design: **+3**
- braki SEO (`title`, `meta description`, `h1`): po **+1**
- wynik końcowy ograniczony do 1–10

## Anty-blokady / higiena scrapingu

- losowy User-Agent
- losowe opóźnienia między requestami
- opcjonalny proxy przez `--proxy`

## Uwagi praktyczne

- Selektory Google Maps i katalogów mogą się zmieniać – to normalne przy scraperach.
- Dla stabilności pipeline warto uruchamiać partiami (`--limit 100-300`) i agregować wyniki.
- Przed większą skalą rozważ rotację proxy i retry queue.
