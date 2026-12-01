# Free Past Performance Collector

The collector runs daily (10:35 UTC) and after a successful production deployment, with the same serialized D1 writer group as other data jobs. It uses the existing document scanner and does not buy Firecrawl credits.

Source review: both requested TheFreePPs directory URLs returned HTTP 403 during the 2026-11-26 review. Equibase prohibits automated access and Brisnet requires express written permission. The default collector records these sources as blocked; it makes no automated requests to them.

For a separately verified, permitted source, configure the repository variable `FREE_PP_APPROVED_SOURCES` as a JSON object mapping HTTPS URL prefixes to the documented permission and source label. Only links within explicitly approved prefixes are eligible. Review permission for automated download, local retention, processing and optional private archive export before adding a source. The collector checks robots.txt and rejects redirects and HTTP access refusals, without proxy escalation. Firecrawl is only used following successful ordinary HTTPS access and a verified free-plan balance above 100 credits, at most five basic scrapes per run. Direct PDFs cost zero Firecrawl credits.

The Documents page reports URL and import counts and source errors. The manual workflow's archive option exports originals in ZIP parts below 60 MB, each original below 8 MB. The existing document readers determine supported PP and chart fields; unrecognized layouts require new validated parsers. No historical records are fabricated for inaccessible sources.

Eligible URLs are refreshed at most once a day. The collector sends ETag and
Last-Modified validators when available and hashes successful response bodies
before scanning or importing them again. It stops contacting a host for the
rest of the run on a refusal, rate limit, or server error. Temporary failures
back off for one, two, four, and then eight days. A run handles at most 20
eligible URLs and registers at most 40 discovered links. Among due URLs, card
date and evidence gaps guide document priority. A name match in a link title
is used only to order retrieval. The document parsers still match facts to
the associated card. ZIP exports through Actions require a private repository.

## Other sources reviewed for permanent history

| Source | Coverage and data | Access, budget, and decision |
| --- | --- | --- |
| Equibase research dataset | U.S. past performances and charts for calendar year 2023 | Announced as complimentary for development, research, and evaluation. Confirm the terms accompanying the dataset before retaining, deploying, or redistributing it. Use an authorized supplied copy and the existing canonical importer after validating the format. [Announcement](https://jockeyclub.com/Default.asp?area=10&section=Resources&story=1452) |
| Equibase workouts and chart PDFs | Track and training-center works, official chart details | Public to view. Use authorized local documents. Automated website retrieval stays disabled under existing terms. [Workouts](https://tvg.equibase.com/static/workout/) [Terms](https://www.equibase.com/about/terms.cfm) |
| BRISnet and BrisWatch | Past performances and chart files, coverage varies by product | Authentication and charges vary. Automated access requires written permission. Personal access does not establish redistribution rights. [Membership agreement](https://www.brisnet.com/cgi-bin/static.cgi?header=off&page=view_bris_terms) |
| HorseRacingAPI | U.S., GB, Ireland, France, and South Africa from 2022, including runner finishes and connections | Published terms prohibit rebuilding or republishing its database. No permanent-history ingestion configured. [Provider and terms](https://horseracingapi.org/) |
| Turf Archive | Breeders' Cup history, linked programs and results | Publisher cites DRF and other rightsholders. Automation, retention, and redistribution permission for the underlying material remain unverified. No adapter enabled. [Sources](https://turfarchive.com/about/) |
| Betfair Historical Data | Timestamped exchange prices and settlements | Requires a registered account and entitlement to the selected package. Some packages may be free. Retention and use depend on the historical data terms. No subscription or integration enabled. [Historical portal](https://historicdata.betfair.com/ExchangeHistoricalStore/) [Data specification](https://historicdata.betfair.com/files/Betfair-Historical-Data-Feed-Specification.pdf) |
| Public Hong Kong and Singapore racing repositories | Historical research datasets with region-specific coverage | Public hosting and code licenses leave upstream racing data rights unverified. No production import enabled. [Example dataset and provenance](https://github.com/eprochasson/horserace_data) |
