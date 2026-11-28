# Tomorrow's data refresh

The evening workflow refreshes tomorrow's tote cards through the existing shared
PuntersEdge budget, enriches them using FormFav's documented free form endpoint,
and creates fallback cards only from complete FormFav fields at explicitly known
US thoroughbred tracks. Unknown or mixed-code venues and conflicting race identities
are not created from FormFav alone. No odds, workout, speed figure or full PP line
is invented from a form string. FormFav free coverage is not guaranteed; it is
personal-use only (https://formfav.com/pricing/). The regular morning cycle still runs.

The workflow runs at 23:30 UTC and after a successful production deployment when
REINMAN_ENABLED is true. Manual dispatch is also available. Existing secrets,
serialized writer group, and D1 budget guards are reused. The coverage report
counts actual stored races and active runners, plus individual field availability.
It does not claim completeness against the entire racing market. Raw cards remain
in the authenticated database; only aggregate coverage is exported because this
repository is public. The report is available from the workflow run summary and
tomorrow-coverage artifact. Do not redistribute provider data without a license.

ThoroughWiz explicitly prohibits bulk scraping (https://thoroughwiz.com/terms).
Turf Archive attributes its entries, charts and PPs to licensed third-party sources
(https://turfarchive.com/about/); neither website is automatically harvested.
The existing approved free-PP collector remains available for permitted originals.
