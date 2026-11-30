"""Preuzima dnevne CSV cjenike benzinskih postaja (INA, Petrol, Tifon) i iz
njih izdvaja retke koji bi mogli biti voda.

Izlaz: benzinske/sirovo/<lanac>.json, oblika
  {chain, date, published, products: {barkod: [naziv, kolicina]},
   stations: [{n: naziv postaje, file, r: [[barkod, cijena, sidrena, akcija, dostupno, oznaka]]}]}

Sirove datoteke se ne spremaju u repozitorij; build.py od njih radi podatke stranice.

Pokretanje:  python benzinske/fetch.py [YYYY-MM-DD]
Bez datuma uzima danasnji dan, a za lanac koji danas jos nije objavio
cjenik vraca se do 6 dana unatrag.
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, 'sirovo')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'

# Siroko: sve sto bi moglo biti voda. Precizno filtriranje radi build.py.
WRE = re.compile(r'VOD[AEI]\b|VODA|JANA|JAMNICA|JAMN\.|STUDENA|STUDENAC|CETINA|DONAT|RADENSKA|R[OÖ]MER|ROEMER|PANNA|PELLEG'
                 r'|SMART|ZALA|KALA\b|KALNI|MIVELA|DINARA|AQUA|KISELJAK|SVETI ROK|FONTE|SENSATION|SENS\.', re.I)


def get(url, tries=4, binary=False):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*', 'Accept-Language': 'hr,en;q=0.8'})
            with urllib.request.urlopen(req, timeout=60) as r:
                b = r.read()
            if binary:
                return b
            for enc in ('utf-8-sig', 'cp1250'):
                try:
                    return b.decode(enc)
                except UnicodeDecodeError:
                    pass
            return b.decode('utf-8', 'replace')
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 + 3 * k)
    raise RuntimeError(f'{url}: {last}')


def rows_of(text):
    lines = [l for l in text.splitlines() if l.strip()]
    return [l.split(';') for l in lines[1:]]


def collect(chain, date, published, items, parse):
    """items: [(naziv postaje, url, ime datoteke)]; parse(cols) -> (naziv, kolicina, barkod, cijena, sidrena, oznaka, dostupno)"""
    out = {'chain': chain, 'date': date, 'published': published, 'products': {}, 'stations': [None] * len(items), 'errors': []}

    def one(k):
        name, url, fname = items[k]
        try:
            text = get(url)
        except Exception as e:  # noqa: BLE001
            out['errors'].append(f'{fname}: {e}')
            return
        rows = []
        for c in rows_of(text):
            try:
                naziv, kol, bc, cijena, sidrena, oznaka, dost = parse(c)
            except (IndexError, ValueError):
                continue
            if not (WRE.search(naziv) or WRE.search(c[2] if len(c) > 2 else '')):
                continue
            bc = bc.strip() or ('N:' + naziv)
            out['products'][bc] = [naziv, kol]
            rows.append([bc, cijena, sidrena, 1 if oznaka else 0, 1 if dost else 0, oznaka])
        out['stations'][k] = {'n': name, 'file': fname, 'r': rows}

    with cf.ThreadPoolExecutor(8) as ex:
        list(ex.map(one, range(len(items))))
    out['stations'] = [s for s in out['stations'] if s]
    return out


def days_back(start, n=7):
    return [start - dt.timedelta(days=i) for i in range(n)]


# ---------------- INA ----------------
def ina(day):
    for d in days_back(day):
        ds = d.strftime('%Y%m%d')
        first = json.loads(get(f'https://www.ina.hr/wp-json/ina/v1/price-lists?page=1&date={ds}'))
        files = list(first.get('files') or [])
        if not files:
            continue
        for p in range(2, int(first.get('pages') or 1) + 1):
            files += json.loads(get(f'https://www.ina.hr/wp-json/ina/v1/price-lists?page={p}&date={ds}')).get('files') or []
        items = []
        times = []
        for f in files:
            n = f['name']
            m = re.search(r'_(\d{8})_(\d{4})\.csv$', n)
            if m:
                times.append(m.group(2))
            name = re.sub(r'_S\d{3}_\d+_\d{8}_\d{4}\.csv$', '', re.sub(r'^MPM_', '', n)).replace('_', ' ')
            items.append((name, f['url'], n))
        # Naziv proizvoda;Sifra;Marka;JM;Cijena za JM;Maloprodajna cijena;Poseban oblik prodaje;Sidrena cijena;Barkod;Dostupnost;Artikl/usluga
        parse = lambda c: (c[0], '', c[8], c[5], c[7], c[6].strip(), c[9].strip().upper().startswith('DOSTUPNO'))
        pub = {'date': d.isoformat(), 'from': min(times) if times else None, 'to': max(times) if times else None}
        return collect('ina', d.isoformat(), pub, items, parse)
    raise RuntimeError('INA: nema cjenika u zadnjih 7 dana')


# ---------------- Petrol ----------------
def petrol(day):
    page = get('https://www.petrol.hr/maloprodajni-cjenici')
    items, dates = [], []
    for m in re.finditer(r'href="(https://www\.petrol\.si/cos/store-documents/[0-9a-f-]+\.csv[^"]*)".*?list-documents__title">([^<]+)<', page, re.S):
        url, title = html.unescape(m.group(1)), html.unescape(m.group(2)).strip()
        dm = re.search(r'_(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})', title)
        if dm:
            dates.append((dm.group(1), dm.group(2) + dm.group(3)))
        name = re.sub(r'_\d+_\d{4}-\d{2}-\d{2}T.*$', '', re.sub(r'^PM_', '', title)).replace('_', ' ').strip()
        items.append((name, url, title))
    if not items:
        raise RuntimeError('Petrol: na stranici nema poveznica na cjenike')
    # NAZIV;TIP;SIFRA;MARKA;JM;MALOPRODAJNA CIJENA;POSEBAN OBLIK PRODAJE;CIJENA/JM;DATUM SIDRENE;SIDRENA CIJENA;VALUTA;BARKOD;DOSTUPNOST
    parse = lambda c: (c[0], '', c[11], c[5], c[9], c[6].strip(), 'zalih' in c[12].lower())
    newest = max(d for d, _ in dates) if dates else day.isoformat()
    tt = [t for d, t in dates if d == newest]
    pub = {'date': newest, 'from': min(tt) if tt else None, 'to': max(tt) if tt else None,
           'stations_other_dates': sum(1 for d, _ in dates if d != newest)}
    return collect('petrol', newest, pub, items, parse)


# ---------------- Tifon ----------------
def tifon(day):
    base = 'https://tifon.hr/hr/vozite-se-s-nama/popis-maloprodajnih-cijena/'
    for d in days_back(day):
        page = get(base + '?tab=proizvodi&date=' + d.isoformat())
        items, times = [], []
        for m in re.finditer(r'mdf-file-name">([^<]+)</span>\s*<a[^>]+href="([^"]+\.csv)"', page):
            label, href = html.unescape(m.group(1)).strip(), m.group(2)
            if d.strftime('%Y%m%d') not in href:
                continue
            parts = label.split('_')
            tm = re.search(r'_(\d{4})$', label)
            if tm:
                times.append(tm.group(1))
            items.append((parts[1].strip() if len(parts) > 1 else label, urllib.parse.urljoin(base, href), label))
        if not items:
            continue
        # Naziv;Sifra;Marka;Neto kolicina;JM;Cijena za JM;Maloprodajna cijena;Poseban oblik (DA/NE);Naziv posebnog oblika;Bazna cijena;Barkod;Dostupnost
        parse = lambda c: (c[0], c[3], c[10], c[6], c[9], (c[8].strip() or 'DA') if c[7].strip().upper() == 'DA' else '',
                           not c[11].strip().lower().startswith('nedostup'))
        pub = {'date': d.isoformat(), 'from': min(times) if times else None, 'to': max(times) if times else None}
        return collect('tifon', d.isoformat(), pub, items, parse)
    raise RuntimeError('Tifon: nema cjenika u zadnjih 7 dana')


def main():
    day = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else dt.datetime.now(dt.timezone(dt.timedelta(hours=1))).date()
    os.makedirs(OUT, exist_ok=True)
    summary, failed = {}, []
    for cid, fn in (('ina', ina), ('petrol', petrol), ('tifon', tifon)):
        t0 = time.time()
        try:
            d = fn(day)
        except Exception as e:  # noqa: BLE001
            failed.append(cid)
            summary[cid] = {'error': str(e)[:500]}
            print(f'{cid}: GRESKA {e}', flush=True)
            continue
        with open(os.path.join(OUT, cid + '.json'), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, separators=(',', ':'))
        summary[cid] = {'date': d['date'], 'published': d['published'], 'stations': len(d['stations']),
                        'rows': sum(len(s['r']) for s in d['stations']), 'products': len(d['products']),
                        'errors': len(d['errors']), 'first_errors': d['errors'][:3], 'seconds': round(time.time() - t0)}
        print(cid, json.dumps(summary[cid], ensure_ascii=False), flush=True)
    with open(os.path.join(OUT, 'sazetak.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    if len(failed) == 3:
        sys.exit(1)


if __name__ == '__main__':
    main()
