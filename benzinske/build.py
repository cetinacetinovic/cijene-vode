"""Od sirovih izvoza (benzinske/sirovo/*.json, radi ih fetch.py) radi podatke
stranice app/benzinske/cijene.json.

- Vode se prepoznaju po barkodu iz benzinske/osnova/proizvodi.json. Nova voda
  (barkod koji nije na popisu) dodaje se ako naziv jasno kaze da je voda; takve
  se ispisu na kraju, a spremaju se i u osnova/proizvodi.json da sljedeci tjedan
  zadrze isti redni broj.
- Postaje idu redom iz benzinske/osnova/postaje.json (karta ih povezuje po rednom
  broju), nove na kraj.
- Racunaju se samo vode koje je postaja u cjeniku oznacila kao dostupne.
- Cijene se spremaju kako su u cjeniku; povratnu naknadu INA-i dodaje stranica.
"""
import datetime as dt
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(ROOT), 'app', 'benzinske')
NAMES = {'ina': 'INA', 'petrol': 'Petrol', 'tifon': 'Tifon'}
URLS = {'ina': 'https://www.ina.hr/cjenici/', 'petrol': 'https://www.petrol.hr/maloprodajni-cjenici',
        'tifon': 'https://tifon.hr/hr/vozite-se-s-nama/popis-maloprodajnih-cijena'}

# Isto pravilo kao u prvoj obradi (26. 11. 2026.): bez povratne staklene ambalaze, sokova i sl.
EXCLUDE = re.compile(r'PEPSI|PRO SPORT|ARANCIATA|LIMONATA|AQUARIUS|AQUA\.CRV|ITU IMEX|SAKUPLJ|POV\.AMB\.$', re.I)
# Za nove barkodove: naziv mora jasno reci da je voda ...
WATER = re.compile(r'\bVODA\b|MIN\.?\s?VODA|MINERALNA|IZVORSKA|\bJANA\b|JAMNICA|STUDENA|STUDENAC|CETINA|RADENSKA|DONAT MG|MIVELA'
                   r'|SAN PELLEG|ACQUA PANNA|R[OÖ]MERQUELLE|SMARTWATER|\bZALA\b|KALNI[ČC]KA|SVETI ROK|KISELJAK', re.I)
# ... a ne smije biti nista od ovoga
NOT_WATER = re.compile(r'[ČC]AJ|\bTEA\b|\bSOK\b|DESTIL|NAPITAK|\bNAP\.|LIMUNADA|NARAN[ČC]ADA|KOMBO|ENERGY|CIGAR|WIIPOD|SENSATION|SENS\.'
                       r'|VITAMIN|\bVIT\b|VIT\.|AROM|OKUS|LIMUN|LIMET|JAGOD|BRESKV|MANGO|BAZGA|MENTA|FUNK|COLLAGEN|ZA STAKLA'
                       r'|STAKAL|PJENA|PASTA|GEL\b|DRŽAČ|PAPIR|ZEWA|GIFT', re.I)
SPARK = re.compile(r'GAZIR|\bGAZ\b|GAZ\.|MINERALN|JAMNICA|RADENSKA|DONAT|STUDENAC|MIVELA|DINARA|PELLEG|KISELJAK|KALNI', re.I)
BRANDS = [('JANA', 'Jana'), ('JAMNICA', 'Jamnica'), ('STUDENAC', 'Studenac'), ('STUDENA', 'Studena'), ('CETINA', 'Cetina'),
          ('RADENSKA', 'Radenska'), ('DONAT', 'Donat Mg'), ('ROMER', 'Römerquelle'), ('RÖMER', 'Römerquelle'), ('SMART', 'Smartwater'),
          ('ZALA', 'Zala'), ('KALNIČK', 'Kalnička'), ('KALA', 'Kala'), ('SVETI ROK', 'Sveti Rok'), ('PANNA', 'Acqua Panna'),
          ('PELLEG', 'San Pellegrino'), ('MIVELA', 'Mivela Mg'), ('PETROL', 'Petrol'), ('FRESH', 'Fresh')]


def num(s):
    s = (s or '').strip().replace(' ', '')
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    try:
        return float(s)
    except ValueError:
        return None


def volume(name, qty):
    n = name.upper()
    pack = 1
    m = re.search(r'(\d+)\s*\+\s*(\d+)|X\s*(\d+)\s*KOM|(\d+)\s*PACK', n)
    if m:
        pack = int(m.group(1)) + int(m.group(2)) if m.group(1) else int(m.group(3) or m.group(4))
    m = re.search(r'(\d+(?:[.,]\d+)?)\s*(ML|L)\b', n)
    vol = None
    if m:
        vol = float(m.group(1).replace(',', '.')) / (1000 if m.group(2) == 'ML' else 1)
    elif qty:
        v = num(qty)
        if v and 0.1 <= v <= 10:
            vol = v
    return (round(vol, 3) if vol else None), pack


FIX_NAME = {'3859888152038': ('Jamnica', 'Jamnica')}


def new_product(name, qty, bc):
    if EXCLUDE.search(name) or NOT_WATER.search(name) or not WATER.search(name):
        return None
    vol, pack = volume(name, qty)
    if vol is None or not (0.2 <= vol <= 10):
        return None
    n = name.upper()
    brand = next((v for k, v in BRANDS if k in n), '')
    cat = 'neg' if re.search(r'NEGAZ|NEG\.|IZVORSK', n) else ('gaz' if SPARK.search(n) else 'neg')
    if bc in FIX_NAME:
        brand = FIX_NAME[bc][1]
    display = FIX_NAME[bc][0] if bc in FIX_NAME else (brand or ('Mineralna voda' if cat == 'gaz' else 'Voda'))
    if cat == 'gaz' and brand in ('Jana', 'Cetina', 'Studena'):
        display += ' gazirana'
    return [display, brand or display, cat, vol, pack, bc]


def main():
    base = json.load(open(os.path.join(ROOT, 'osnova', 'proizvodi.json'), encoding='utf-8'))
    order = json.load(open(os.path.join(ROOT, 'osnova', 'postaje.json'), encoding='utf-8'))
    P = [list(p) for p in base['proizvodi']]
    bc2p = {b: i for i, p in enumerate(P) for b in (p[5] or '').split('/') if b}
    skip = set(base.get('nisu_vode', []))
    added, report, chains, published = [], {}, [], {}
    for cid in ('ina', 'petrol', 'tifon'):
        path = os.path.join(ROOT, 'sirovo', cid + '.json')
        if not os.path.exists(path):
            print(f'{cid}: nema sirovog izvoza, preskacem', file=sys.stderr)
            continue
        d = json.load(open(path, encoding='utf-8'))
        published[cid] = d['published']
        today = {}
        for s in d['stations']:
            pr, av = {}, set()
            for bc, price, base_p, sp, ok, *_ in s['r']:
                name, qty = d['products'].get(bc, ['', ''])
                if bc in skip:
                    continue
                if bc not in bc2p:
                    if not ok:
                        continue
                    np_ = new_product(name, qty, bc)
                    if not np_:
                        continue
                    same = next((i for i, q in enumerate(P) if q[0] == np_[0] and q[2] == np_[2] and q[3] == np_[3] and q[4] == np_[4]), None)
                    if same is not None:
                        P[same][5] = P[same][5] + '/' + bc
                        bc2p[bc] = same
                    else:
                        bc2p[bc] = len(P)
                        P.append(np_)
                    added.append((cid, bc, name, np_))
                if EXCLUDE.search(name):
                    continue
                pid, p = bc2p[bc], num(price)
                if p is None or p < 0.2:
                    continue
                b = num(base_p)
                if b is not None and b <= 0:
                    b = None
                e = (p, b if (b is not None and abs(b - p) > 0.004) else 0, 1 if sp else 0)
                if pid not in pr or p < pr[pid][0]:
                    pr[pid] = e
                if ok:
                    av.add(pid)
            today[s['n']] = (pr, av)
        known = order['postaje'].setdefault(cid, [])
        new_st = [n for n in today if n not in set(known)]
        known.extend(new_st)
        zones, zidx, stations = [], {}, []
        for n in known:
            pr, av = today.get(n, ({}, set()))
            key = tuple(sorted(pr.items()))
            if key not in zidx:
                zidx[key] = len(zones)
                zones.append([[pid, e[0], e[1]] + ([1] if e[2] else []) for pid, e in key])
            stations.append([n, zidx[key], av])
        report[cid] = {'postaja': len(today), 'nove_postaje': new_st, 'nema_cjenika': [n for n in known if n not in today]}
        chains.append({'id': cid, 'name': NAMES[cid], 'url': URLS[cid], 'zones': zones, 'stations': stations})
    if not chains:
        sys.exit('Nema nijednog sirovog izvoza.')
    NP = len(P)

    def mask_hex(keys):
        bits = [1 if i in keys else 0 for i in range(NP)] + [0] * ((-NP) % 4)
        return ''.join('%x' % int(''.join(map(str, bits[i:i + 4])), 2) for i in range(0, len(bits), 4))

    for c in chains:
        c['stations'] = [[n, z, mask_hex(av)] for n, z, av in c['stations']]
    newest = max(p['date'] for p in published.values())
    data = {'date': dt.date.fromisoformat(newest).strftime('%d.%m.%Y.').lstrip('0').replace('.0', '.'),
            'date_iso': newest, 'published': published,
            'built': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%MZ'),
            'products': P, 'chains': chains}
    os.makedirs(APP, exist_ok=True)
    with open(os.path.join(APP, 'cijene.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    if added:
        base['proizvodi'] = P
        json.dump(base, open(os.path.join(ROOT, 'osnova', 'proizvodi.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    if any(r['nove_postaje'] for r in report.values()):
        json.dump(order, open(os.path.join(ROOT, 'osnova', 'postaje.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    print('Datum cjenika:', newest, json.dumps(published, ensure_ascii=False))
    for cid, r in report.items():
        print(f"{cid}: {r['postaja']} postaja, nove: {r['nove_postaje'][:10]}, bez cjenika: {len(r['nema_cjenika'])}")
    for cid, bc, name, np_ in added:
        print(f'NOVA VODA ({cid}): {bc} {name} -> {np_[0]} {np_[3]} L, {np_[2]}')


if __name__ == '__main__':
    main()
