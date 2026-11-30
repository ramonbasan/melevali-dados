"""Gera o indice de busca offline (busca.db) a partir de JSON do Overpass (OpenStreetMap).

Uso: python -I gerar_busca.py PASTA_JSON SAIDA.db

Arquivos esperados em PASTA_JSON:
  ruas_*.json        way[highway][name]                     (out tags geom qt;)
  enderecos_*.json   nwr[addr:housenumber][addr:street]     (out tags center qt;)
  pois.json          lugares com nome (amenity/shop/...)    (out tags center qt;)  so as categorias de CATEG entram
  lugares_bairros.json  node[place][name]                   (out body qt;)
  municipios.json    relation[boundary=administrative][admin_level=8]  (out body geom;)

Tabelas:
  itens(id, tipo, nome, detalhe, lat, lon, peso)   tipo: 0 rua, 1 lugar, 2 bairro/cidade
  busca  FTS4(texto)  docid = itens.id; texto normalizado (minusculo, sem acento, abreviacoes por extenso)
  numeros(rua, numero, lat, lon)                    numeros de casa por rua (itens.id)
  trechos(cel, rua, la1, lo1, la2, lo2)             trechos de rua em grade (lat/lon * 1e6), para nomear manobras
  info(chave, valor)
"""
import glob
import json
import math
import os
import re
import sqlite3
import sys
import unicodedata
from collections import defaultdict

LAT0, LON0, LAT1, LON1 = -24.05, -47.25, -23.15, -45.95
CEL = 0.005  # grade dos trechos (~500 m)
NX = int(math.ceil((LON1 - LON0) / CEL))

ABREV = {
    'r': 'rua', 'av': 'avenida', 'avn': 'avenida', 'al': 'alameda', 'pc': 'praca', 'pca': 'praca', 'pç': 'praca',
    'est': 'estrada', 'estr': 'estrada', 'rod': 'rodovia', 'tv': 'travessa', 'trav': 'travessa', 'lgo': 'largo',
    'lg': 'largo', 'vd': 'viaduto', 'vl': 'vila', 'jd': 'jardim', 'jdm': 'jardim', 'pq': 'parque', 'res': 'residencial',
    'dr': 'doutor', 'dra': 'doutora', 'prof': 'professor', 'profa': 'professora', 'eng': 'engenheiro', 'gen': 'general',
    'cel': 'coronel', 'cap': 'capitao', 'ten': 'tenente', 'sgt': 'sargento', 'mal': 'marechal', 'brig': 'brigadeiro',
    'pres': 'presidente', 'gov': 'governador', 'sen': 'senador', 'dep': 'deputado', 'ver': 'vereador', 'des': 'desembargador',
    'sto': 'santo', 'sta': 'santa', 'sao': 'sao', 'n': 'nossa', 'sra': 'senhora', 'pe': 'padre', 'fr': 'frei', 'd': 'dom',
    'cond': 'condominio', 'shop': 'shopping',
}

RANK = {'motorway': 6, 'trunk': 6, 'motorway_link': 3, 'trunk_link': 3, 'primary': 5, 'primary_link': 3,
        'secondary': 4, 'secondary_link': 3, 'tertiary': 3, 'tertiary_link': 2, 'unclassified': 2, 'residential': 2,
        'road': 2, 'living_street': 1, 'service': 1, 'pedestrian': 1}

# Offline so o essencial para quem dirige (decisao de 30/11/2026): emergencia, carro e grandes referencias.
# Lojas, restaurantes e o resto ficam para a busca no Google Maps (compartilhar -> Rota Noturna).
CATEG = {  # (chave, valor) -> (rotulo pt-BR, palavras extras para a busca)
    # emergencia e saude
    ('amenity', 'police'): ('Polícia', 'policia delegacia'),
    ('amenity', 'fire_station'): ('Bombeiros', 'bombeiros'),
    ('amenity', 'hospital'): ('Hospital', 'hospital pronto socorro'),
    ('amenity', 'clinic'): ('Clínica / UPA', 'clinica upa ubs posto saude pronto atendimento'),
    ('amenity', 'pharmacy'): ('Farmácia', 'farmacia drogaria'),
    # carro
    ('amenity', 'fuel'): ('Posto de combustível', 'posto gasolina combustivel'),
    ('amenity', 'charging_station'): ('Recarga elétrica', 'recarga eletrico carregador'),
    ('amenity', 'parking'): ('Estacionamento', 'estacionamento'),
    ('shop', 'car_repair'): ('Oficina', 'oficina mecanica mecanico'),
    ('shop', 'tyres'): ('Borracharia / pneus', 'borracharia pneu'),
    # grandes referencias (funcionam como endereco)
    ('aeroway', 'aerodrome'): ('Aeroporto', 'aeroporto'),
    ('railway', 'station'): ('Estação', 'estacao trem metro'),
    ('public_transport', 'station'): ('Estação', 'estacao'),
    ('amenity', 'bus_station'): ('Terminal de ônibus', 'terminal rodoviaria onibus'),
    ('shop', 'mall'): ('Shopping', 'shopping'),
    ('leisure', 'stadium'): ('Estádio', 'estadio'),
    ('leisure', 'park'): ('Parque', 'parque'),
}

PESO_LUGAR = {'Shopping': 9, 'Aeroporto': 10, 'Hospital': 8, 'Estação': 8, 'Estádio': 8, 'Universidade': 7, 'Parque': 6,
              'Terminal de ônibus': 7, 'Supermercado': 5, 'Posto de combustível': 5, 'Museu': 6}


def _n(v):
    m = re.match(r'\s*(\d+)', v or '')
    return int(m.group(1)) if m else 0


def faixas_da_via(t):
    """(faixas no sentido do desenho, no sentido contrario, setas no sentido, setas contrario) ou None.
    So guarda quando ha mais de uma faixa num sentido ou setas por faixa."""
    ow = t.get('oneway')
    mao = -1 if ow == '-1' else 1 if (ow in ('yes', '1', 'true') or t.get('junction') == 'roundabout'
                                       or t.get('highway') in ('motorway', 'motorway_link', 'trunk_link')) else 0
    total = _n(t.get('lanes'))
    if mao:
        n = total
        tl = t.get('turn:lanes', '')
        nf, nb, tf, tb = (n, 0, tl, '') if mao > 0 else (0, n, '', tl)
        if tl and not n:
            nf, nb = (tl.count('|') + 1, 0) if mao > 0 else (0, tl.count('|') + 1)
    else:
        nf = _n(t.get('lanes:forward')); nb = _n(t.get('lanes:backward'))
        if not nf and not nb and total >= 2:
            nf = nb = max(1, total // 2)
        tf = t.get('turn:lanes:forward', ''); tb = t.get('turn:lanes:backward', '')
        if tf and not nf: nf = tf.count('|') + 1
        if tb and not nb: nb = tb.count('|') + 1
    if nf < 2 and nb < 2 and not tf and not tb:
        return None
    return nf, nb, tf, tb


def sem_acento(s):
    return ''.join(c for c in unicodedata.normalize('NFD', s) if unicodedata.category(c) != 'Mn')


def normaliza(s):
    s = sem_acento(s.lower())
    s = re.sub(r"[^a-z0-9ç]+", ' ', s.replace('ç', 'c'))
    return ' '.join(ABREV.get(p, p) for p in s.split())


def carrega(padrao):
    for f in sorted(glob.glob(padrao)):
        d = json.load(open(f, encoding='utf-8'))
        for e in d.get('elements', []):
            yield e


def dist_m(la1, lo1, la2, lo2):
    kx = 111320 * math.cos(math.radians((la1 + la2) / 2))
    return math.hypot((lo2 - lo1) * kx, (la2 - la1) * 110540)


def simplifica(p, tol):
    """Douglas-Peucker em metros (aprox. local)."""
    if len(p) < 3:
        return p
    la0 = p[0][0]
    kx = 111320 * math.cos(math.radians(la0))
    xy = [((q[1]) * kx, q[0] * 110540) for q in p]
    manter = [False] * len(p)
    manter[0] = manter[-1] = True
    pilha = [(0, len(p) - 1)]
    while pilha:
        a, b = pilha.pop()
        ax, ay = xy[a]; bx, by = xy[b]
        dx, dy = bx - ax, by - ay
        L = math.hypot(dx, dy) or 1e-9
        mi, md = -1, tol
        for i in range(a + 1, b):
            d = abs((xy[i][0] - ax) * dy - (xy[i][1] - ay) * dx) / L
            if d > md:
                mi, md = i, d
        if mi >= 0:
            manter[mi] = True
            pilha += [(a, mi), (mi, b)]
    return [q for q, m in zip(p, manter) if m]


class Municipios:
    """Municipio que contem o ponto (contornos admin_level=8, par-impar sobre todos os trechos do contorno)."""
    BANDA = 0.01

    def __init__(self, arquivo):
        self.lista = []  # (nome, bbox, bandas{faixa: [(la1,lo1,la2,lo2)]})
        if not os.path.exists(arquivo):
            return
        for e in json.load(open(arquivo, encoding='utf-8')).get('elements', []):
            nome = e.get('tags', {}).get('name')
            if not nome:
                continue
            bandas = defaultdict(list)
            b = e.get('bounds', {})
            for m in e.get('members', []):
                if m.get('type') != 'way' or m.get('role') not in ('outer', 'inner', ''):
                    continue
                g = [p for p in m.get('geometry', []) if p]
                for k in range(len(g) - 1):
                    a1, o1, a2, o2 = g[k]['lat'], g[k]['lon'], g[k + 1]['lat'], g[k + 1]['lon']
                    for f in range(math.floor(min(a1, a2) / self.BANDA), math.floor(max(a1, a2) / self.BANDA) + 1):
                        bandas[f].append((a1, o1, a2, o2))
            if bandas:
                self.lista.append((nome, (b['minlat'], b['minlon'], b['maxlat'], b['maxlon']), bandas))
        print('municipios', len(self.lista))

    def de(self, la, lo):
        for nome, (a0, o0, a1, o1), bandas in self.lista:
            if not (a0 <= la <= a1 and o0 <= lo <= o1):
                continue
            dentro = False
            for (y1, x1, y2, x2) in bandas.get(math.floor(la / self.BANDA), ()):
                if (y1 > la) != (y2 > la) and lo < x1 + (la - y1) * (x2 - x1) / (y2 - y1):
                    dentro = not dentro
            if dentro:
                return nome
        return None


class Lugares:
    """Bairro mais proximo (nos place=*) e municipio (contorno)."""
    def __init__(self, elementos, municipios=None):
        self.municipios = municipios
        self.bairros, self.cidades = [], []
        for e in elementos:
            t = e.get('tags', {})
            pl = t.get('place')
            if pl in ('suburb', 'neighbourhood', 'quarter'):
                self.bairros.append((e['lat'], e['lon'], t['name']))
            elif pl in ('city', 'town'):
                self.cidades.append((e['lat'], e['lon'], t['name']))
        self.grade = defaultdict(list)
        for b in self.bairros:
            self.grade[(int(b[0] / 0.02), int(b[1] / 0.02))].append(b)

    def bairro(self, la, lo):
        gi, gj = int(la / 0.02), int(lo / 0.02)
        melhor, md = None, 2500
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for b in self.grade.get((gi + di, gj + dj), ()):
                    d = dist_m(la, lo, b[0], b[1])
                    if d < md:
                        melhor, md = b[2], d
        return melhor

    def cidade(self, la, lo):
        if self.municipios:
            m = self.municipios.de(la, lo)
            if m:
                return m
        melhor, md = None, 1e18
        for c in self.cidades:
            d = dist_m(la, lo, c[0], c[1])
            if d < md:
                melhor, md = c[2], d
        return melhor


def main(pasta, saida):
    lug_elems = list(carrega(os.path.join(pasta, 'lugares_bairros.json')))
    lugares = Lugares(lug_elems, Municipios(os.path.join(pasta, 'municipios.json')))
    print('bairros', len(lugares.bairros), 'cidades', len(lugares.cidades))

    # ---- ruas: junta trechos com o mesmo nome que se tocam ou estao a < 250 m ----
    vistos = set()
    vias = []  # (norm, nome, rank, pontos)
    faixas_vias = []  # (pontos, nf, nb, tf, tb): faixas por sentido (f = sentido do desenho da via)
    for e in carrega(os.path.join(pasta, 'ruas_*.json')):
        if e['type'] != 'way' or e['id'] in vistos or 'geometry' not in e:
            continue
        vistos.add(e['id'])
        t = e['tags']
        pts = [(g['lat'], g['lon']) for g in e['geometry'] if g]
        if len(pts) < 2:
            continue
        vias.append((normaliza(t['name']), t['name'], RANK.get(t.get('highway'), 1), pts))
        fx = faixas_da_via(t)
        if fx:
            faixas_vias.append((pts,) + fx)
    print('vias', len(vias))

    por_nome = defaultdict(list)
    for i, v in enumerate(vias):
        por_nome[v[0]].append(i)
    pai = list(range(len(vias)))

    def raiz(i):
        while pai[i] != i:
            pai[i] = pai[pai[i]]
            i = pai[i]
        return i

    for idx in por_nome.values():
        # celulas de 250 m por ponto extremo/medio
        cel = defaultdict(list)
        for i in idx:
            p = vias[i][3]
            for q in (p[0], p[len(p) // 2], p[-1]):
                cel[(int(q[0] / 0.0025), int(q[1] / 0.0025))].append(i)
        for (ci, cj), lst in cel.items():
            viz = []
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    viz += cel.get((ci + di, cj + dj), [])
            for j in viz:
                a, b = raiz(lst[0]), raiz(j)
                if a != b:
                    pai[a] = b
            for j in lst[1:]:
                a, b = raiz(lst[0]), raiz(j)
                if a != b:
                    pai[a] = b

    grupos = defaultdict(list)
    for i in range(len(vias)):
        grupos[raiz(i)].append(i)
    print('ruas (agrupadas)', len(grupos))

    if os.path.exists(saida):
        os.remove(saida)
    db = sqlite3.connect(saida)
    c = db.cursor()
    c.executescript("""
        CREATE TABLE itens(id INTEGER PRIMARY KEY, tipo INTEGER, nome TEXT, detalhe TEXT, lat REAL, lon REAL, peso INTEGER);
        CREATE VIRTUAL TABLE busca USING fts4(texto);
        CREATE TABLE numeros(rua INTEGER, numero INTEGER, lat REAL, lon REAL);
        CREATE TABLE trechos(cel INTEGER, rua INTEGER, la1 INTEGER, lo1 INTEGER, la2 INTEGER, lo2 INTEGER);
        CREATE TABLE faixas(cel INTEGER, la1 INTEGER, lo1 INTEGER, la2 INTEGER, lo2 INTEGER, nf INTEGER, nb INTEGER, tf TEXT, tb TEXT);
        CREATE TABLE info(chave TEXT PRIMARY KEY, valor TEXT);
    """)

    proximo_id = [1]

    def novo_item(tipo, nome, detalhe, la, lo, peso, texto):
        i = proximo_id[0]; proximo_id[0] += 1
        c.execute('INSERT INTO itens VALUES (?,?,?,?,?,?,?)', (i, tipo, nome, detalhe, la, lo, peso))
        c.execute('INSERT INTO busca(docid, texto) VALUES (?,?)', (i, texto))
        return i

    ruas_por_nome = defaultdict(list)  # norm -> [(id, la, lo)]
    n_trechos = 0
    for membros in grupos.values():
        nomes = defaultdict(float)
        comp = 0.0
        rank = 1
        melhor_via, melhor_len = None, -1
        for i in membros:
            norm, nome, rk, p = vias[i]
            L = sum(dist_m(p[k][0], p[k][1], p[k + 1][0], p[k + 1][1]) for k in range(len(p) - 1))
            nomes[nome] += L
            comp += L
            rank = max(rank, rk)
            if L > melhor_len:
                melhor_via, melhor_len = i, L
        nome = max(nomes, key=nomes.get)
        p = vias[melhor_via][3]
        la, lo = p[len(p) // 2]
        bairro, cidade = lugares.bairro(la, lo), lugares.cidade(la, lo)
        detalhe = ', '.join(x for x in (bairro, cidade) if x)
        peso = rank * 10 + min(9, int(comp / 1000))
        rid = novo_item(0, nome, detalhe, la, lo, peso, normaliza(nome))
        ruas_por_nome[vias[melhor_via][0]].append((rid, la, lo))
        for i in membros:
            pts = simplifica(vias[i][3], 6)
            for k in range(len(pts) - 1):
                (a1, o1), (a2, o2) = pts[k], pts[k + 1]
                gx = int((min(o1, o2) - LON0) / CEL); gy = int((min(a1, a2) - LAT0) / CEL)
                gx2 = int((max(o1, o2) - LON0) / CEL); gy2 = int((max(a1, a2) - LAT0) / CEL)
                for gyy in range(gy, gy2 + 1):
                    for gxx in range(gx, gx2 + 1):
                        if 0 <= gxx < NX and gyy >= 0:
                            c.execute('INSERT INTO trechos VALUES (?,?,?,?,?,?)',
                                      (gyy * NX + gxx, rid, round(a1 * 1e6), round(o1 * 1e6), round(a2 * 1e6), round(o2 * 1e6)))
                            n_trechos += 1
    print('trechos', n_trechos)

    # ---- faixas (para mostrar em qual faixa ficar na manobra) ----
    n_fx = 0
    for pts, nf, nb, tf, tb in faixas_vias:
        pts = simplifica(pts, 4)
        for k in range(len(pts) - 1):
            (a1, o1), (a2, o2) = pts[k], pts[k + 1]
            gx = int((min(o1, o2) - LON0) / CEL); gy = int((min(a1, a2) - LAT0) / CEL)
            gx2 = int((max(o1, o2) - LON0) / CEL); gy2 = int((max(a1, a2) - LAT0) / CEL)
            for gyy in range(gy, gy2 + 1):
                for gxx in range(gx, gx2 + 1):
                    if 0 <= gxx < NX and gyy >= 0:
                        c.execute('INSERT INTO faixas VALUES (?,?,?,?,?,?,?,?,?)',
                                  (gyy * NX + gxx, round(a1 * 1e6), round(o1 * 1e6), round(a2 * 1e6), round(o2 * 1e6), nf, nb, tf, tb))
                        n_fx += 1
    print('trechos com faixas', n_fx)

    # ---- numeros de casa: liga a rua de mesmo nome mais proxima (ate 1,5 km) ----
    vistos = set(); n_num = 0
    for e in carrega(os.path.join(pasta, 'enderecos_*.json')):
        k = (e['type'], e['id'])
        if k in vistos:
            continue
        vistos.add(k)
        t = e.get('tags', {})
        la = e.get('lat') or (e.get('center') or {}).get('lat')
        lo = e.get('lon') or (e.get('center') or {}).get('lon')
        m = re.match(r'\s*(\d+)', t.get('addr:housenumber', ''))
        if la is None or not m:
            continue
        cands = ruas_por_nome.get(normaliza(t['addr:street']))
        if not cands:
            continue
        rid, d = min(((r[0], dist_m(la, lo, r[1], r[2])) for r in cands), key=lambda x: x[1])
        if d > 1500:
            continue
        c.execute('INSERT INTO numeros VALUES (?,?,?,?)', (rid, int(m.group(1)), la, lo))
        n_num += 1
    print('numeros', n_num)

    # ---- lugares ----
    vistos = set(); n_lug = 0
    for e in carrega(os.path.join(pasta, 'pois.json')):
        k = (e['type'], e['id'])
        if k in vistos:
            continue
        vistos.add(k)
        t = e.get('tags', {})
        la = e.get('lat') or (e.get('center') or {}).get('lat')
        lo = e.get('lon') or (e.get('center') or {}).get('lon')
        if la is None:
            continue
        cat = None
        for chave in ('amenity', 'shop', 'tourism', 'leisure', 'aeroway', 'railway', 'public_transport'):
            if (chave, t.get(chave)) in CATEG:
                cat = CATEG[(chave, t[chave])]
                break
        if not cat:
            continue
        rotulo, extra = cat
        marca = t.get('brand', '')
        end = ' '.join(x for x in (t.get('addr:street'), t.get('addr:housenumber')) if x)
        local = end or lugares.bairro(la, lo) or ''
        cidade = lugares.cidade(la, lo)
        detalhe = ' · '.join(x for x in (rotulo, ', '.join(y for y in (local, cidade) if y)) if x)
        peso = PESO_LUGAR.get(rotulo, 3) * 10
        novo_item(1, t['name'], detalhe, la, lo, peso, normaliza(' '.join((t['name'], marca, extra))))
        n_lug += 1
    print('lugares', n_lug)

    # ---- bairros e cidades ----
    for la, lo, nome in lugares.cidades:
        novo_item(2, nome, 'Cidade', la, lo, 95, normaliza(nome))
    for la, lo, nome in lugares.bairros:
        cid = lugares.cidade(la, lo)
        novo_item(2, nome, 'Bairro' + (', ' + cid if cid else ''), la, lo, 60, normaliza(nome))

    c.executescript("""
        CREATE INDEX trechos_cel ON trechos(cel);
        CREATE INDEX faixas_cel ON faixas(cel);
        CREATE INDEX numeros_rua ON numeros(rua, numero);
    """)
    c.executemany('INSERT INTO info VALUES (?,?)', [
        ('versao', '1'), ('lat0', str(LAT0)), ('lon0', str(LON0)), ('cel', str(CEL)), ('nx', str(NX)),
        ('fonte', 'OpenStreetMap (ODbL) via Overpass')])
    c.execute("INSERT INTO busca(busca) VALUES('optimize')")
    db.commit()
    c.execute('VACUUM')
    db.close()
    print('ok', saida, os.path.getsize(saida) // 1024 // 1024, 'MB')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
