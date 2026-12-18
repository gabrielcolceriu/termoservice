"""Constante pentru integrarea TermoService Iași."""

from __future__ import annotations

DOMAIN = "termoservice"

BASE_URL = "https://tsiasi.ro"

# HA nu are o constantă pentru leu.
CURRENCY_RON = "RON"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_ORIGIN = "origin"
CONF_APARTMENT_LABEL = "apartment_label"
CONF_METER_NAMES = "meter_names"

# Numele contoarelor, în ordinea coloanelor din tabelul de pe site. Site-ul
# livrează celulele pozițional, fără etichete, deci ordinea e singura legătură.
DEFAULT_METER_NAMES = ["Baie", "Bucătărie"]

# Un singur ciclu de citire pe zi. Site-ul publică date lunare, deci mai des
# n-ar aduce nimic — iar în august 2026 integrarea a fost blocată exact pentru
# că bătea serverul în buclă.
UPDATE_INTERVAL_HOURS = 24

# Protecție anti-blocare. Un ciclu normal consumă ~5 requesturi; bugetul lasă
# loc pentru un prim import de istoric fără să depășească.
MAX_REQUESTS_PER_DAY = 60
MIN_REQUEST_INTERVAL_SECONDS = 1.5

# Importul de istoric se face în tranșe, nu într-un singur ciclu. Un burst de
# ~35 de pagini e exact ce a dus la limitare; așa durează câteva zile, dar nu
# ridică niciun semnal. Progresul se salvează după fiecare pagină.
MAX_HISTORY_PAGES_PER_CYCLE = 8

# La 429 ne oprim complet pe durata asta, fără retry. Serverul nu ne spune cât
# ține fereastra, deci presupunem cel mai rău caz în loc să bâjbâim.
RATE_LIMIT_COOLDOWN_HOURS = 24

STORAGE_VERSION = 1

# Versiunea parserului care a produs cache-ul. Se incrementează când o citire
# greșită a putut ajunge pe disc: la încărcare, un cache mai vechi e aruncat și
# istoricul se recitește. Fără asta, o pagină citită greșit rămâne marcată ca
# „făcută" și importul nu se mai reia niciodată.
CACHE_PARSER_VERSION = 2
STORAGE_KEY = f"{DOMAIN}_history"

# Rutele folosite. Lista e închisă intenționat: nu se ghicesc căi noi.
PATH_LOGIN = "/login"
PATH_CONSUMPTION = "/contul-meu/consum-apa"
PATH_PAYMENTS = "/contul-meu/istoric-plati"
PATH_DEBTS = "/contul-meu/sume-de-plata"
PATH_NOTIFICATIONS = "/contul-meu/notificari"

COMPONENT_CONSUMPTION = "Consumption"
COMPONENT_PAYMENTS = "Payments/History"
COMPONENT_SUMMARY = "Summary"
COMPONENT_NOTIFICATIONS = "Notifications/Index"

# Tipul de notificare prin care site-ul confirmă că indexul a fost înregistrat.
NOTIFICATION_CONSUMPTION_SAVED = "consumption-saved"
