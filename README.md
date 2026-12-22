# Leads: a lead generation plugin for Claude Code

**Find the local businesses most likely to buy what you sell, anywhere in the world, and get a scored call list in Excel.**

```
/leads:leads websites for dentists and physiotherapists in Gent and surroundings
```

What the list looks like (invented businesses, a few of the columns):

| Score | Priority | Business | Why it scored |
|---|---|---|---|
| 100 | call first | Example Dental | no website, 48 reviews at 4.8, a recent review, owner manages the profile, mobile number |
| 80 | good | Sample Physio | only a Facebook page, 23 reviews at 4.2, a recent review, landline |
| 57 | later | Demo Orthodontics | site not mobile-friendly and without https, 14 reviews at 4.6, a recent review, landline |

[Install it](#install): you need Python 3.11+ and the free Google Maps Extractor app.

You say what you sell. Claude describes the customer most likely to buy it, and you correct that until it fits. Then you name an area ("Lyon", "Austin and Dallas", "Gent and surroundings"). The tool takes the businesses Google Maps lists there, checks each one's website, and ranks them by how close they are to that ideal customer. It started as a tool for selling websites, and that profile is built in: no site, or a broken, slow or outdated one, and a busy, reachable business. The list comes out as an Excel file with, for each lead:
- the reason for its score;
- an opening line for the call;
- the owner and company facts where a public register has them;
- columns for your call notes.

It works as a plugin for [Claude Code](https://claude.com/claude-code), which runs the Maps searches, builds the list and checks it for you. It also works on its own from the command line.

## How it works

1. **Agree.** What you sell, who the ideal customer is, and where to look. Claude saves the agreed customer as a profile and offers it again next time.
2. **Search.** The free [Google Maps Extractor](https://www.omkar.cloud/google-maps-extractor/download) desktop app by omkar.cloud searches Google Maps on your own computer: one business type in one city per search, 200 searches a month on its free plan.
3. **Build.** `lead_list` reads the app's saved results directly:
   - it drops closed places and keeps one lead per website and per phone number;
   - it reads every lead's website (cached, read again after 90 days) for problems and email addresses;
   - it looks for websites the Maps profile doesn't link;
   - it looks the company up in its country's public register (France; the UK with a key; Belgian numbers from the business's own site);
   - optionally, it checks the best leads' websites on Google PageSpeed;
   - it scores each lead out of 100 with the profile's rules and writes a CSV and an Excel file.
4. **Call.** Claude adds an opening line for the top leads. You type under Status and Notes in the Excel file while calling; the next build carries them over and moves worked leads to the bottom.
5. **Learn.** Once you've called through a list, Claude compares the leads that went well with the ones that didn't, rule by rule, and proposes better points for that product.

## What a lead scores

A profile is a JSON file that says what is sold, who the ideal customer is, and how many points each fact about a lead is worth: its Maps category, reviews and rating, what customers write in those reviews, whether it has a website and what is wrong with it, whether it runs ads, how long the company exists, and so on. A profile can also name things to look for on each lead's homepage, such as a webshop platform or a jobs page, and leave out leads you don't want at all, such as those that already take bookings online. Claude writes one for each product you agree on and keeps it in the data folder under `profiles/`. The format and the full list of facts are in [skills/leads/SKILL.md](skills/leads/SKILL.md), under "Profiles".

The built-in profile, [profiles/websites.json](profiles/websites.json), scores for selling websites:

| Signal | Points |
|---|---|
| No website (only a social or booking page) | 40 (45) |
| Own website: under construction 30, doesn't load 20, not mobile-friendly 15, slow on phones 10, no https 10, copyright 3+ years old 10 | up to 35 |
| With `--booking`: no online booking 10, nothing new in the sitemap for a year 10 | within the 35 |
| Reviews: 5+, 10+, 20+, 40+, 100+ | 6, 12, 20, 25, 30 |
| Rating 4.0+ / 4.5+ (from 5 reviews) | 5 / 10 |
| A review in the last year | 5 |
| Owner manages the Maps profile | 10 |
| Mobile number (another number: 5) | 10 |

Under 5 reviews a lead is capped at 65.

For every profile the tiers are: 90+ "call first", 70+ "good", the rest "later".

## Install

You need Python 3.11 or newer and the Google Maps Extractor app.

**As a Claude Code plugin** (recommended):

```
/plugin marketplace add RobbeHeynderickx/Leads-generator-agent
/plugin install leads@website-leads
```

Then type `/leads:leads` and answer its questions, or say it all at once:

```
/leads:leads
/leads:leads websites for dentists and physiotherapists in Gent and surroundings
/leads:leads booking software for hair salons in the province of Antwerp
```

On first use Claude sets up the Python environment in the plugin's data folder, which survives updates. It asks which country you call from, and where your lists should go (by default a `Leads` folder in your Documents).

**From a clone**, without installing:

```
git clone https://github.com/RobbeHeynderickx/Leads-generator-agent.git
cd Leads-generator-agent
python -m venv .venv
```

Install the dependencies (`httpx` and `openpyxl`) with `.venv\Scripts\python.exe -m pip install -r requirements.txt` on Windows, or `.venv/bin/python -m pip install -r requirements.txt` elsewhere. Then open Claude Code in this folder and use `/leads`.

Check it works: `.venv/bin/python test_leads.py` (Windows: `.venv\Scripts\python.exe test_leads.py`).

**Where the app keeps its results.** The tool finds them on its own on Windows (`%APPDATA%\googlemapsextractor\task_results\tasks`). It also looks in the usual macOS and Linux app-data folders. If it says it found no searches, point it to the app's `task_results/tasks` folder: use `--maps-results <folder>`, or set the `MAPS_RESULTS_DIR` environment variable.

**Optional free keys**, set as environment variables:
- `PAGESPEED_API_KEY`: [Google PageSpeed Insights API](https://developers.google.com/speed/docs/insights/v5/get-started) key. It turns on the mobile speed check; without it, Google's shared quota is always used up.
- `COMPANIES_HOUSE_API_KEY`: [Companies House](https://developer.company-information.service.gov.uk) key, for owner and company facts on UK leads.

## Use it from the command line

Run your searches in the Google Maps Extractor app first, then:

```
python -X utf8 lead_list.py --only "dentist|orthodontist" --where "lyon" --dial-from FR --out data/exports/leads-dentists-lyon.csv
```

(`python` here is the one in `.venv`.)

| Option | What it does |
|---|---|
| `--profile FILE` | The profile to score with (default `profiles/websites.json`) |
| `--only REGEX` | Keep these main Maps categories, e.g. `"dentist\|orthodontist"` |
| `--exclude REGEX` | Drop these categories, e.g. shops: `"store\|shop\|supplier"` |
| `--where REGEX` | Keep places found by searches in these cities, e.g. `"lyon\|grenoble"` |
| `--dial-from CC` | Your country: its numbers are written as you dial them at home, others with their `+code` |
| `--country CODES` | Keep places in these countries, e.g. `FR` or `BE,NL` |
| `--postcode REGEX` | Keep these postcodes, e.g. `"^69"`; a lead that hides its address goes by its nearest neighbour's |
| `--skip REGEX` | Drop businesses by name, with every listing of the same phone, e.g. chains or existing customers |
| `--saved` | Write no list: print the searches already saved (for `--where`) and the categories they found |
| `--dutch-speaking` | Keep only Flanders and the Netherlands |
| `--booking` | Also read whether a site has online booking and a fresh sitemap, for profiles that score those gaps (a `books_online` rule turns it on by itself) |
| `--speed N` | Check the N best leads with a website on PageSpeed (default 30; needs the key) |
| `--history FOLDER` | Carry Status and Notes over from the Excel lists in this folder |
| `--learn` | Write no list: print how the leads you called (a Status in `--history`) turned out, per rule of the profile |
| `--good REGEX`, `--bad REGEX` | With `--learn`: the statuses that mean a good and a bad call, e.g. `"interested\|sold"` and `"not interested"` |
| `--data FOLDER` | Where caches, hand-recorded facts and lists live (default `data/`) |
| `--maps-results FOLDER` | The app's `task_results/tasks` folder, if not found on its own |
| `--out FILE.csv` | Where to write the list; the `.xlsx` goes next to it |

Record what you find out by hand, and it lands in the next build:

```
python company_info.py "<phone>" --site example.com
python company_info.py "<phone>" --pitch "201 reviews at 4.9, but only a Facebook page"
python company_info.py --pitches pitches.json
python company_info.py "<phone>" --books-online yes
python company_info.py "<phone>" --owner "Jan Voorbeeld"
python company_info.py "<phone>" --number 0203.201.340 --started 2019-04-01 --legal-form BV
```

`--number` is for Belgian enterprise numbers, which are checked on their check digits.

## Your data

Everything stays on your computer, in the data folder: cached websites and homepages, register answers, PageSpeed scores, hand-recorded facts, CSV imports and built lists. That's `data/` in a clone, or the plugin's own data folder. It is left out of git.

The tool contacts only the businesses' own websites, the public registers and, with a key, Google PageSpeed.

## Use it responsibly

- The Maps data comes from the Google Maps Extractor app; its use is between you, omkar.cloud and Google's terms.
- The website check reads each business's public pages and caches them, at most ten sites at a time. Requests to your own network and private addresses are refused.
- Register lookups stay within the services' published rate limits.
- Before you cold-call or email, check the rules where your leads are:
  - do-not-call registers (Belgium's Do Not Call Me, France's Bloctel);
  - consent rules (the Netherlands needs prior consent for calls to sole traders);
  - data-protection law such as the GDPR for the names and email addresses on your list.

## License

AGPL-3.0-only, see [LICENSE](LICENSE). Copyright and third-party notices are in [NOTICE](NOTICE).
