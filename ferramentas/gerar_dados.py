"""Gera os dados de radares e limites de velocidade do app a partir de JSON do Overpass (OpenStreetMap).

Uso: python -I gerar_dados.py radares.json limites.json PASTA_ASSETS

radares.json: node[highway=speed_camera] + relation[enforcement=maxspeed] (out body; >; out skel qt;)
limites.json: way[highway][maxspeed] (out tags geom qt;)

Saida (little-endian):
  radares.bin  int n; n x (int lat_e6, int lon_e6, short limite, short direcao)   direcao -1 = qualquer
  limites.bin  float lat0, float lon0, float celula, int nx, int ny;
               int inicio[nx*ny+1] (indice do primeiro segmento de cada celula);
               segmentos: (int lat1_e6, int lon1_e6, int lat2_e6, int lon2_e6, byte limite, byte mao_unica)
"""
import json
import math
import re
import struct
import sys

LAT0, LON0, LAT1, LON1 = -24.05, -47.25, -23.15, -45.95
CEL = 0.01  # ~1 km


def num(v):
    m = re.match(r'\s*(\d+)', v or '')
    return int(m.group(1)) if m else 0


CARD = {'N': 0, 'NNE': 22, 'NE': 45, 'ENE': 67, 'E': 90, 'ESE': 112, 'SE': 135, 'SSE': 157,
        'S': 180, 'SSW': 202, 'SW': 225, 'WSW': 247, 'W': 270, 'WNW': 292, 'NW': 315, 'NNW': 337}


def direcao(v):
    if not v:
        return -1
    v = v.strip().upper()
    if v in CARD:
        return CARD[v]
    m = re.match(r'^(\d+(\.\d+)?)$', v)
    return int(float(m.group(1))) % 360 if m else -1


def rumo(la1, lo1, la2, lo2):
    y = math.sin(math.radians(lo2 - lo1)) * math.cos(math.radians(la2))
    x = math.cos(math.radians(la1)) * math.sin(math.radians(la2)) - math.sin(math.radians(la1)) * math.cos(math.radians(la2)) * math.cos(math.radians(lo2 - lo1))
    return int(math.degrees(math.atan2(y, x))) % 360


def sentido_pelas_vias(cams, padrao):
    """Radar sem 'direction' em cima de uma pista de mao unica herda o sentido dela
    (assim o radar da pista contraria de uma avenida nao vale para voce)."""
    import glob
    seg = {}  # celula ~110 m -> [(la1, lo1, la2, lo2, mao_unica)]
    C = 0.001
    for f in glob.glob(padrao):
        for w in json.load(open(f, encoding='utf-8')).get('elements', []):
            if w.get('type') != 'way' or 'geometry' not in w:
                continue
            t = w.get('tags', {})
            ow = t.get('oneway')
            mao = -1 if ow == '-1' else 1 if (ow in ('yes', '1', 'true') or t.get('junction') == 'roundabout'
                                               or t.get('highway') in ('motorway', 'motorway_link', 'trunk_link')) else 0
            g = [(q['lat'], q['lon']) for q in w['geometry'] if q]
            for k in range(len(g) - 1):
                (a1, o1), (a2, o2) = g[k], g[k + 1]
                if mao < 0:
                    (a1, o1), (a2, o2) = (a2, o2), (a1, o1)
                for ci in range(int(math.floor(min(a1, a2) / C)), int(math.floor(max(a1, a2) / C)) + 1):
                    for cj in range(int(math.floor(min(o1, o2) / C)), int(math.floor(max(o1, o2) / C)) + 1):
                        seg.setdefault((ci, cj), []).append((a1, o1, a2, o2, mao != 0))
    novos = 0
    for c in cams.values():
        if c[3] >= 0:
            continue
        la, lo = c[0], c[1]
        kx = 111320 * math.cos(math.radians(la))
        melhor, md = None, 10.0  # ate 10 m da pista
        ci, cj = int(math.floor(la / C)), int(math.floor(lo / C))
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for (a1, o1, a2, o2, mao) in seg.get((ci + di, cj + dj), ()):
                    ax, ay = (o1 - lo) * kx, (a1 - la) * 110540
                    bx, by = (o2 - lo) * kx, (a2 - la) * 110540
                    vx, vy = bx - ax, by - ay
                    L2 = vx * vx + vy * vy
                    if L2 == 0:
                        continue
                    tt = max(0, min(1, -(ax * vx + ay * vy) / L2))
                    d = math.hypot(ax + tt * vx, ay + tt * vy)
                    if d < md:
                        md, melhor = d, (a1, o1, a2, o2, mao)
        if melhor and melhor[4]:  # a pista mais perto e de mao unica
            c[3] = rumo(melhor[0], melhor[1], melhor[2], melhor[3])
            novos += 1
    print('sentido herdado da pista de mao unica:', novos)


def radares(entrada, saida, vias=None):
    e = json.load(open(entrada, encoding='utf-8'))['elements']
    nos = {x['id']: x for x in e if x['type'] == 'node'}
    cams = {}
    for x in e:
        t = x.get('tags', {})
        if x['type'] == 'node' and t.get('highway') == 'speed_camera':
            cams[x['id']] = [x['lat'], x['lon'], num(t.get('maxspeed')), direcao(t.get('direction'))]
    for r in (x for x in e if x['type'] == 'relation'):
        papel = {}
        for m in r['members']:
            if m['type'] == 'node' and m['ref'] in nos:
                papel.setdefault(m['role'], nos[m['ref']])
        dev = papel.get('device')
        if not dev:
            continue
        c = cams.setdefault(dev['id'], [dev['lat'], dev['lon'], 0, -1])
        if not c[2]:
            c[2] = num(r['tags'].get('maxspeed'))
        de = papel.get('from')
        if c[3] < 0 and de:  # sentido de quem vem do "from" ate o radar
            c[3] = rumo(de['lat'], de['lon'], dev['lat'], dev['lon'])
    if vias:
        sentido_pelas_vias(cams, vias)
    with open(saida, 'wb') as f:
        f.write(struct.pack('<i', len(cams)))
        for la, lo, lim, d in cams.values():
            f.write(struct.pack('<iihh', round(la * 1e6), round(lo * 1e6), lim, d))
    print('radares', len(cams), 'com limite', sum(1 for c in cams.values() if c[2]), 'com sentido', sum(1 for c in cams.values() if c[3] >= 0))


def simplifica(p, tol):
    """Douglas-Peucker em metros (aproximacao plana local)."""
    if len(p) < 3:
        return p
    k = math.cos(math.radians(p[0][0]))
    xy = [((b - p[0][1]) * 111320 * k, (a - p[0][0]) * 110540) for a, b in p]
    manter = [False] * len(p)
    manter[0] = manter[-1] = True
    pilha = [(0, len(p) - 1)]
    while pilha:
        i, j = pilha.pop()
        (x1, y1), (x2, y2) = xy[i], xy[j]
        dx, dy = x2 - x1, y2 - y1
        L = math.hypot(dx, dy) or 1e-9
        melhor, idx = 0, -1
        for m in range(i + 1, j):
            d = abs(dy * (xy[m][0] - x1) - dx * (xy[m][1] - y1)) / L
            if d > melhor:
                melhor, idx = d, m
        if melhor > tol:
            manter[idx] = True
            pilha += [(i, idx), (idx, j)]
    return [q for q, ok in zip(p, manter) if ok]


def limites(entrada, saida):
    e = json.load(open(entrada, encoding='utf-8'))['elements']
    nx, ny = math.ceil((LON1 - LON0) / CEL), math.ceil((LAT1 - LAT0) / CEL)
    celulas = [[] for _ in range(nx * ny)]
    total = 0
    for w in e:
        if w['type'] != 'way' or 'geometry' not in w:
            continue
        t = w['tags']
        lim = num(t.get('maxspeed'))
        if not 5 <= lim <= 130:
            continue
        uni = 1 if t.get('oneway') in ('yes', '1', 'true') or t.get('junction') == 'roundabout' else (2 if t.get('oneway') == '-1' else 0)
        pts = simplifica([(g['lat'], g['lon']) for g in w['geometry']], 4.0)
        for (a1, b1), (a2, b2) in zip(pts, pts[1:]):
            seg = (round(a1 * 1e6), round(b1 * 1e6), round(a2 * 1e6), round(b2 * 1e6), lim, uni)
            cx0, cx1 = sorted((int((b1 - LON0) / CEL), int((b2 - LON0) / CEL)))
            cy0, cy1 = sorted((int((a1 - LAT0) / CEL), int((a2 - LAT0) / CEL)))
            for cy in range(max(0, cy0), min(ny - 1, cy1) + 1):
                for cx in range(max(0, cx0), min(nx - 1, cx1) + 1):
                    celulas[cy * nx + cx].append(seg)
            total += 1
    with open(saida, 'wb') as f:
        f.write(struct.pack('<fffii', LAT0, LON0, CEL, nx, ny))
        ini = 0
        for c in celulas:
            f.write(struct.pack('<i', ini))
            ini += len(c)
        f.write(struct.pack('<i', ini))
        for c in celulas:
            for s in c:
                f.write(struct.pack('<iiiibb', *s))
    print('segmentos', total, 'gravados', ini)


if __name__ == '__main__':
    # argv[4] opcional: arquivos de ruas do Overpass (way[highway][name], out tags geom) para o sentido dos radares
    radares(sys.argv[1], sys.argv[3] + '/radares.bin', sys.argv[4] if len(sys.argv) > 4 else None)
    limites(sys.argv[2], sys.argv[3] + '/limites.bin')
