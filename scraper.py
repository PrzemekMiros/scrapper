#!/usr/bin/env python3
"""Lead scraper for local businesses with website quality auditing.

Pipeline:
1) Collect companies from Google Maps and Polish business directories.
2) Extract website and contact email.
3) Analyze website quality (mobile/SSL/performance/design/SEO).
4) Score leads (higher score = worse website = hotter lead).
5) Export CSV or JSON for outreach.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Sequence
from urllib.parse import quote_plus, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

try:
    from playwright.async_api import async_playwright
except ImportError:  # Optional dependency for JS-heavy pages.
    async_playwright = None

DEFAULT_INDUSTRIES = [
    "mechanik",
    "budowlanka",
    "restauracja",
    "prawnik",
    "salon kosmetyczny",
    "lekarz",
]

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36",
]

EMAIL_REGEX = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)


@dataclass
class Lead:
    name: str
    industry: str
    location: str
    source: str
    website: str = ""
    email: str = ""
    phone: str = ""
    address: str = ""
    reviews: str = ""
    score: int = 0
    issues: list[str] = field(default_factory=list)
    auto_audit: str = ""
    personalized_line: str = ""


class HttpClient:
    def __init__(self, timeout: int = 20, proxy: str | None = None, delay_range: tuple[float, float] = (0.4, 1.3)):
        self.timeout = timeout
        self.proxy = proxy
        self.delay_range = delay_range

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": random.choice(USER_AGENTS), "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8"}

    def get(self, url: str) -> requests.Response:
        time.sleep(random.uniform(*self.delay_range))
        proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else None
        response = requests.get(url, headers=self._headers(), timeout=self.timeout, proxies=proxies)
        response.raise_for_status()
        return response


class DirectoryScraper:
    def __init__(self, http: HttpClient):
        self.http = http

    def scrape_panorama(self, query: str, limit: int) -> list[Lead]:
        url = f"https://www.pf.pl/wyniki/{quote_plus(query)}"
        return self._scrape_generic_directory(url, "panoramafirm", limit)

    def scrape_pkt(self, query: str, limit: int) -> list[Lead]:
        url = f"https://www.pkt.pl/szukaj/{quote_plus(query)}"
        return self._scrape_generic_directory(url, "pkt", limit)

    def scrape_oferteo(self, query: str, limit: int) -> list[Lead]:
        url = f"https://www.oferteo.pl/{quote_plus(query)}"
        return self._scrape_generic_directory(url, "oferteo", limit)

    def _scrape_generic_directory(self, url: str, source: str, limit: int) -> list[Lead]:
        leads: list[Lead] = []
        try:
            response = self.http.get(url)
        except Exception:
            return leads

        soup = BeautifulSoup(response.text, "html.parser")
        cards = soup.select("article, .company-item, .result-item, .listing-item")

        for card in cards[:limit]:
            name = _text(card.select_one("h2, h3, .name, .company-name"))
            if not name:
                continue
            website = _first_href(card.select_one("a[href^='http']"))
            phone = _text(card.select_one("a[href^='tel:'], .phone, .tel"))
            address = _text(card.select_one("address, .address, .company-address"))
            leads.append(
                Lead(name=name, industry="", location="", source=source, website=website, phone=phone, address=address)
            )
        return leads


class GoogleMapsScraper:
    def __init__(self, headless: bool = True):
        self.headless = headless

    async def scrape(self, query: str, limit: int) -> list[Lead]:
        if async_playwright is None:
            print("[WARN] Playwright not installed; skipping Google Maps scraping.")
            return []

        search_url = f"https://www.google.com/maps/search/{quote_plus(query)}"
        leads: list[Lead] = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=self.headless)
            context = await browser.new_context(user_agent=random.choice(USER_AGENTS), locale="pl-PL")
            page = await context.new_page()
            await page.goto(search_url, timeout=90_000)
            await page.wait_for_timeout(5000)

            for _ in range(8):
                await page.mouse.wheel(0, 4000)
                await page.wait_for_timeout(1200)

            cards = await page.query_selector_all("div.Nv2PK")
            for card in cards[:limit]:
                name_el = await card.query_selector("div.qBF1Pd")
                meta_el = await card.query_selector("div.W4Efsd:last-child")
                phone_el = await card.query_selector("span.UsdlK")
                link_el = await card.query_selector("a.hfpxzc")

                name = (await name_el.inner_text()) if name_el else ""
                meta = (await meta_el.inner_text()) if meta_el else ""
                phone = (await phone_el.inner_text()) if phone_el else ""
                maps_url = await link_el.get_attribute("href") if link_el else ""

                if name:
                    leads.append(
                        Lead(
                            name=name.strip(),
                            industry="",
                            location="",
                            source="google_maps",
                            address=meta.strip(),
                            phone=phone.strip(),
                            website=maps_url or "",
                        )
                    )
            await browser.close()

        return leads


class EmailFinder:
    CONTACT_PATHS = ["/kontakt", "/kontakt/", "/contact", "/contact-us"]

    def __init__(self, http: HttpClient):
        self.http = http

    def find(self, website: str) -> str:
        if not website:
            return ""
        normalized = _normalize_url(website)
        candidates = {normalized}
        candidates.update(urljoin(normalized, path) for path in self.CONTACT_PATHS)

        found: set[str] = set()
        for url in candidates:
            try:
                response = self.http.get(url)
            except Exception:
                continue
            found.update(EMAIL_REGEX.findall(response.text))
            soup = BeautifulSoup(response.text, "html.parser")
            for a in soup.select("a[href^='mailto:']"):
                href = a.get("href", "").replace("mailto:", "").strip()
                if href:
                    found.add(href)

        if found:
            return sorted(found)[0]

        host = urlparse(normalized).netloc.replace("www.", "")
        return f"kontakt@{host}" if host else ""


class WebsiteAnalyzer:
    def __init__(self, http: HttpClient):
        self.http = http

    def analyze(self, website: str) -> tuple[int, list[str], str]:
        if not website:
            issues = ["brak strony www"]
            return 10, issues, self._audit_text(issues)

        url = _normalize_url(website)
        issues: list[str] = []
        score = 0

        if not url.startswith("https://"):
            score += 2
            issues.append("brak SSL")

        try:
            start = time.perf_counter()
            response = self.http.get(url)
            elapsed = time.perf_counter() - start
        except Exception:
            issues.extend(["strona niedostępna", "brak SSL"])
            return 10, issues, self._audit_text(issues)

        if elapsed > 3.5:
            score += 2
            issues.append("wolna strona")

        soup = BeautifulSoup(response.text, "html.parser")

        if not soup.select_one("meta[name='viewport']"):
            score += 3
            issues.append("brak mobile")

        has_old_markup = bool(soup.select("table")) or "style=" in response.text.lower()
        uses_framework = any(token in response.text.lower() for token in ["bootstrap", "tailwind", "bulma", "foundation"])
        if has_old_markup and not uses_framework:
            score += 3
            issues.append("przestarzały design")

        if not soup.title or not soup.title.get_text(strip=True):
            score += 1
            issues.append("brak title")
        if not soup.select_one("meta[name='description']"):
            score += 1
            issues.append("brak meta description")
        if not soup.select_one("h1"):
            score += 1
            issues.append("brak H1")

        final = min(max(score, 1), 10)
        return final, issues, self._audit_text(issues)

    @staticmethod
    def _audit_text(issues: Sequence[str]) -> str:
        if not issues:
            return "Strona wygląda nowocześnie i nie wykryto istotnych problemów technicznych."
        lead = " i ".join(issues[:2])
        return f"Strona ma problemy: {lead} — to może obniżać konwersję i liczbę klientów."


class LeadPipeline:
    def __init__(
        self,
        location: str,
        industries: list[str],
        limit: int,
        include_maps: bool,
        include_directories: bool,
        proxy: str | None,
        headless: bool,
    ):
        self.location = location
        self.industries = industries
        self.limit = limit
        self.include_maps = include_maps
        self.include_directories = include_directories
        self.http = HttpClient(proxy=proxy)
        self.dir_scraper = DirectoryScraper(self.http)
        self.maps_scraper = GoogleMapsScraper(headless=headless)
        self.email_finder = EmailFinder(self.http)
        self.analyzer = WebsiteAnalyzer(self.http)

    async def run(self) -> list[Lead]:
        all_leads: list[Lead] = []
        per_query_limit = max(1, self.limit // max(1, len(self.industries)))

        for industry in self.industries:
            query = f"{industry} {self.location}"

            if self.include_maps:
                maps = await self.maps_scraper.scrape(query, per_query_limit)
                for lead in maps:
                    lead.industry = industry
                    lead.location = self.location
                all_leads.extend(maps)

            if self.include_directories:
                directory_leads = []
                directory_leads.extend(self.dir_scraper.scrape_panorama(query, per_query_limit // 3 + 1))
                directory_leads.extend(self.dir_scraper.scrape_pkt(query, per_query_limit // 3 + 1))
                directory_leads.extend(self.dir_scraper.scrape_oferteo(query, per_query_limit // 3 + 1))
                for lead in directory_leads:
                    lead.industry = industry
                    lead.location = self.location
                all_leads.extend(directory_leads)

        deduped = self._dedupe(all_leads)
        for lead in deduped:
            lead.website = self._resolve_website_if_maps_link(lead.website)
            lead.email = self.email_finder.find(lead.website)
            lead.score, lead.issues, lead.auto_audit = self.analyzer.analyze(lead.website)
            lead.personalized_line = self._build_personalized_line(lead)

        deduped.sort(key=lambda x: x.score, reverse=True)
        return deduped[: self.limit]

    @staticmethod
    def _build_personalized_line(lead: Lead) -> str:
        if not lead.issues:
            return f"Sprawdziłem stronę {lead.name} — wygląda dobrze, ale mogę zaproponować wzrost konwersji."
        issues = ", ".join(lead.issues[:2])
        return f"Zauważyłem, że Państwa strona ma problemy ({issues}), co może zniechęcać klientów mobilnych."

    @staticmethod
    def _resolve_website_if_maps_link(url: str) -> str:
        if "google.com/maps" in url or "goo.gl/maps" in url:
            return ""
        return url

    @staticmethod
    def _dedupe(leads: Iterable[Lead]) -> list[Lead]:
        seen: set[tuple[str, str]] = set()
        out: list[Lead] = []
        for lead in leads:
            key = (lead.name.strip().lower(), lead.location.strip().lower())
            if key in seen:
                continue
            seen.add(key)
            out.append(lead)
        return out


def _text(node) -> str:
    if not node:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def _first_href(node) -> str:
    if not node:
        return ""
    return node.get("href", "").strip()


def _normalize_url(url: str) -> str:
    raw = url.strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    return raw


def save_csv(leads: list[Lead], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "name",
                "industry",
                "location",
                "source",
                "website",
                "email",
                "phone",
                "address",
                "reviews",
                "score",
                "issues",
                "auto_audit",
                "personalized_line",
            ],
        )
        writer.writeheader()
        for lead in leads:
            row = asdict(lead)
            row["issues"] = "|".join(lead.issues)
            writer.writerow(row)


def save_json(leads: list[Lead], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [asdict(lead) for lead in leads]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Scraper firm lokalnych z analizą jakości strony")
    parser.add_argument("--location", required=True, help="Miasto/lokalizacja, np. Warszawa")
    parser.add_argument("--industries", nargs="+", default=DEFAULT_INDUSTRIES, help="Lista branż")
    parser.add_argument("--limit", type=int, default=100, help="Docelowa liczba wyników")
    parser.add_argument("--output", default="output/leads.csv", help="Ścieżka output CSV/JSON")
    parser.add_argument("--proxy", default=None, help="Opcjonalny proxy URL")
    parser.add_argument("--disable-maps", action="store_true", help="Wyłącz scraping Google Maps")
    parser.add_argument("--disable-directories", action="store_true", help="Wyłącz katalogi firm")
    parser.add_argument("--show-top", type=int, default=15, help="Ile top leadów wypisać na stdout")
    parser.add_argument("--headed", action="store_true", help="Uruchom przeglądarkę w trybie z GUI")
    return parser


async def _main() -> None:
    args = build_arg_parser().parse_args()
    pipeline = LeadPipeline(
        location=args.location,
        industries=args.industries,
        limit=args.limit,
        include_maps=not args.disable_maps,
        include_directories=not args.disable_directories,
        proxy=args.proxy,
        headless=not args.headed,
    )

    leads = await pipeline.run()
    out_path = Path(args.output)
    if out_path.suffix.lower() == ".json":
        save_json(leads, out_path)
    else:
        save_csv(leads, out_path)

    print(f"Saved {len(leads)} leads -> {out_path}")
    for lead in leads[: args.show_top]:
        issues = ", ".join(lead.issues) if lead.issues else "brak krytycznych"
        print(f"[{lead.score}/10] {lead.name} | {lead.website or '-'} | {lead.email or '-'} | {issues}")


if __name__ == "__main__":
    asyncio.run(_main())
