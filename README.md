# TermoService Iași — Home Assistant Integration

<p align="center">
  <img src="custom_components/termoservice/brand/icon.png" alt="TermoService" width="120">
</p>

<p align="center">
  <a href="https://github.com/hacs/integration"><img src="https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge" alt="HACS: Custom"></a>
  <img src="https://img.shields.io/badge/version-0.6.0-blue?style=for-the-badge" alt="Version">
  <img src="https://img.shields.io/badge/HA-2024.12%2B-brightgreen?style=for-the-badge&logo=home-assistant" alt="Home Assistant">
  <img src="https://img.shields.io/badge/license-MIT-lightgrey?style=for-the-badge" alt="License">
</p>

<p align="center">
  Integrare care se conectează la portalul <strong>tsiasi.ro</strong> și aduce consumul de apă și istoricul plăților direct în Home Assistant.
</p>

---

## Ce face această integrare?

Se conectează la portalul **[tsiasi.ro](https://tsiasi.ro)** al furnizorului Termo Service Iași S.A. și creează senzori pentru:

- 💧 **Consum apă rece** — index și consum lunar, per contor
- 💳 **Istoricul plăților** — ultima plată, total plătit în anul curent, istoric complet
- ✅ **Confirmarea indexului** — site-ul confirmă explicit luna în care indexul a fost înregistrat
- 🛡️ **Diagnostic** — câte requesturi a consumat ultimul ciclu

> **v0.6.0 — rescriere completă.** Portalul a trecut de pe Livewire pe Inertia.js, deci vechiul scraper nu mai funcționa. Integrarea e acum complet async (fără `requests`/`beautifulsoup4`) și are protecție anti-blocare.

---

## Protecție anti-blocare

Furnizorul limitează traficul (HTTP 429) și poate restricționa contul. Integrarea tratează asta ca o cerință de proiectare, nu ca pe un accident:

| Mecanism | Valoare |
|----------|--------:|
| Interval între cicluri | **24 h**, fix |
| Pauză minimă între requesturi | 1,5 s |
| Buget propriu de requesturi | 60 / 24 h |
| La HTTP 429 | **oprire totală 24 h, fără retry** |

Reîncercarea în fereastra de 429 doar o prelungește, deci integrarea nu reîncearcă deloc.

**Istoricul se importă o singură dată** și se păstrează în `.storage`. Ciclul zilnic citește doar prima pagină din fiecare listă și o îmbină peste cache: ~5 requesturi pe zi, nu ~35. Nimic nu se pierde la restart.

Lista de rute atinse e închisă în `const.py`. Integrarea nu descoperă și nu ghicește endpointuri — enumerarea de căi e exact ce declanșează WAF-ul.

---

## Senzori disponibili

### 💧 Apă rece

| Senzor | Descriere |
|--------|-----------|
| `<Contor> index` | Indexul contorului la ultima citire publicată |
| `<Contor> consum lunar` | Consumul contorului în ultima lună publicată |
| Consum apă rece lunar | Suma consumurilor tuturor contoarelor |
| Ultima lună citită | Luna ultimei citiri, în forma `MM.YYYY` |
| Index luna curentă | `Trimis` / `Netrimis`, confirmat de site |
| Istoric consum | Număr de luni cunoscute; atribut `luni` cu tot istoricul |

Numele contoarelor se configurează din opțiunile integrării. Site-ul livrează coloanele **fără etichete**, deci ordinea e singura legătură cu contoarele fizice.

### 💳 Plăți

| Senzor | Descriere | Atribute |
|--------|-----------|----------|
| Ultima plată | Suma ultimei plăți (RON) | `destinatie`, `tip`, `plătitor`, `serie`, `numar` |
| Data ultimei plăți | Data ultimei plăți | — |
| Total plătit anul curent | Suma plăților din anul în curs | — |
| Istoric plăți | Număr de plăți cunoscute | `plati` (data, suma, destinatie, tip) |

### 🛡️ Diagnostic

| Senzor | Descriere | Atribute |
|--------|-----------|----------|
| Requesturi ultimul ciclu | Requesturi consumate în ciclul curent | `requesturi_24h`, `blocat_pana` |

---

## Instalare

### Prin HACS (recomandat)

1. În HACS → **⋮ → Custom Repositories**
2. URL: `https://github.com/gabrielcolceriu/termoservice` — Categorie: **Integration**
3. Instalează **TermoService Iași** și repornește Home Assistant

### Manual

Copiază folderul `custom_components/termoservice/` în `config/custom_components/` și repornește HA.

---

## Configurare

**Settings → Devices & Services → + Add Integration → TermoService Iasi**

Introdu email-ul și parola de la [tsiasi.ro](https://tsiasi.ro). Apartamentul se descoperă automat din cont.

### Numele contoarelor

**Settings → Devices & Services → TermoService → ⚙️**

Scrie numele separate prin virgulă, în ordinea coloanelor din tabelul de consum (implicit `Baie, Bucătărie`).

### Intervalul de actualizare nu e configurabil

Intenționat. Datele de pe portal sunt lunare, iar opțiunea de a scurta intervalul a fost exact cauza blocării contului în august 2026.

---

## Nu e implementat încă

- **Sumele de plată** (total de plată, cost întreținere, articole de debit) — existau în v0.5.x, dar forma datelor în varianta Inertia nu e cunoscută.
- **Trimiterea indexului din HA** (`termoservice.trimite_index`) — endpointul s-a schimbat odată cu portalul.

Ambele cer câte o observație făcută în perioada de trimitere (în jurul datei de 20 a lunii). Vezi issue-urile deschise.

---

## Cerințe

- Home Assistant 2024.12+
- Cont activ pe [tsiasi.ro](https://tsiasi.ro)
- Nicio dependență Python suplimentară

---

## Disclaimer

Această integrare **nu este asociată oficial** cu Termo Service Iași S.A. Datele sunt preluate exclusiv din contul personal al utilizatorului, cu credențialele lui, la un ciclu pe zi. Utilizează integrarea responsabil, respectând termenii și condițiile furnizorului.

---

<p align="center">
  Dezvoltat cu ❤️ de <a href="https://github.com/gabrielcolceriu">Gabriel Colceriu</a> — Iași, România
</p>
