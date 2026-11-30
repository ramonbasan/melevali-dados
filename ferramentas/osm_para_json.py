"""Converte um recorte do OpenStreetMap (.osm.pbf) nos mesmos JSON que o Overpass devolvia,
para que gerar_dados.py e gerar_busca.py funcionem sem mudar nada (usado pelo robo do GitHub).

Uso: python osm_para_json.py RECORTE.osm.pbf PASTA_SAIDA

Gera em PASTA_SAIDA:
  radares.json         node[highway=speed_camera], node/relation[enforcement=maxspeed] (+ nos dos membros)
  vias_radar.json      vias (highway) que passam por um radar, com geometria
  limites.json         way[highway][maxspeed], com geometria
  ruas_1.json          way[highway~RUAS][name], com geometria
  enderecos_1.json     nwr[addr:housenumber][addr:street], com centro
  pois.json            lugares com nome nas categorias da busca, com centro
  lugares_bairros.json node[place~...][name]
  municipios.json      relation[boundary=administrative][admin_level=8], membros com geometria e bounds

Precisa de: pip install osmium
"""
import json
import os
import sys

import osmium

RUAS = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential', 'living_street',
        'service', 'road', 'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link', 'pedestrian'}
LUGARES = {'city', 'town', 'village', 'suburb', 'neighbourhood', 'quarter', 'hamlet'}
POI = {'amenity': {'police', 'fire_station', 'hospital', 'clinic', 'pharmacy', 'fuel', 'charging_station', 'parking', 'bus_station'},
       'shop': {'car_repair', 'tyres', 'mall'}, 'aeroway': {'aerodrome'}, 'railway': {'station'},
       'public_transport': {'station'}, 'leisure': {'stadium', 'park'}}


def tags(o):
    return {t.k: t.v for t in o.tags}


def eh_poi(t):
    return 'name' in t and any(t.get(k) in v for k, v in POI.items())


def eh_endereco(t):
    return 'addr:housenumber' in t and 'addr:street' in t


def eh_municipio(t):
    return t.get('boundary') == 'administrative' and t.get('admin_level') == '8' and 'name' in t


def eh_radar_rel(t):
    return t.get('enforcement') == 'maxspeed'


class Passo1(osmium.SimpleHandler):
    """So relacoes: quais nos e vias os membros precisam."""
    def __init__(self):
        super().__init__()
        self.nos, self.vias = set(), set()

    def relation(self, r):
        t = tags(r)
        if eh_radar_rel(t):
            self.nos.update(m.ref for m in r.members if m.type == 'n')
        if eh_municipio(t) or eh_poi(t) or eh_endereco(t):
            self.vias.update(m.ref for m in r.members if m.type == 'w')


def caixa(pts):
    las = [p['lat'] for p in pts]; los = [p['lon'] for p in pts]
    return min(las), min(los), max(las), max(los)


class Passo2(osmium.SimpleHandler):
    def __init__(self, p1):
        super().__init__()
        self.p1 = p1
        self.out = {k: [] for k in ('radares', 'vias_radar', 'limites', 'ruas_1', 'enderecos_1', 'pois', 'lugares_bairros', 'municipios')}
        self.cams = set()
        self.nos_rel = {}   # id -> elemento (nos de relacoes de radar)
        self.geo = {}       # id da via -> geometria (membros de relacoes)

    def node(self, n):
        if not n.location.valid():
            return
        t = tags(n)
        el = {'type': 'node', 'id': n.id, 'lat': n.location.lat, 'lon': n.location.lon}
        if t.get('highway') == 'speed_camera' or eh_radar_rel(t):
            self.out['radares'].append(dict(el, tags=t))
            if t.get('highway') == 'speed_camera':
                self.cams.add(n.id)
        elif n.id in self.p1.nos:
            self.nos_rel[n.id] = el
        if t.get('place') in LUGARES and 'name' in t:
            self.out['lugares_bairros'].append(dict(el, tags=t))
        if eh_endereco(t):
            self.out['enderecos_1'].append(dict(el, tags=t))
        if eh_poi(t):
            self.out['pois'].append(dict(el, tags=t))

    def way(self, w):
        t = tags(w)
        hw = t.get('highway')
        radar = hw and any(n.ref in self.cams for n in w.nodes)
        quer = (hw and ('maxspeed' in t or (hw in RUAS and 'name' in t))) or radar or eh_endereco(t) or eh_poi(t) or w.id in self.p1.vias
        if not quer:
            return
        g = [{'lat': n.location.lat, 'lon': n.location.lon} for n in w.nodes if n.location.valid()]
        if len(g) < 2:
            return
        el = {'type': 'way', 'id': w.id, 'tags': t, 'geometry': g}
        if radar:
            self.out['vias_radar'].append(dict(el, nodes=[n.ref for n in w.nodes]))
        if hw and 'maxspeed' in t:
            self.out['limites'].append(el)
        if hw in RUAS and 'name' in t:
            self.out['ruas_1'].append(el)
        if eh_endereco(t) or eh_poi(t):
            a0, o0, a1, o1 = caixa(g)
            c = {'type': 'way', 'id': w.id, 'tags': t, 'center': {'lat': (a0 + a1) / 2, 'lon': (o0 + o1) / 2}}
            if eh_endereco(t):
                self.out['enderecos_1'].append(c)
            if eh_poi(t):
                self.out['pois'].append(c)
        if w.id in self.p1.vias:
            self.geo[w.id] = g

    def relation(self, r):
        t = tags(r)
        if eh_radar_rel(t):
            mem = [{'type': {'n': 'node', 'w': 'way', 'r': 'relation'}[m.type], 'ref': m.ref, 'role': m.role} for m in r.members]
            self.out['radares'].append({'type': 'relation', 'id': r.id, 'tags': t, 'members': mem})
        if eh_municipio(t) or eh_poi(t) or eh_endereco(t):
            mem, todos = [], []
            for m in r.members:
                if m.type == 'w' and m.ref in self.geo:
                    mem.append({'type': 'way', 'ref': m.ref, 'role': m.role, 'geometry': self.geo[m.ref]})
                    todos += self.geo[m.ref]
            if not todos:
                return
            a0, o0, a1, o1 = caixa(todos)
            if eh_municipio(t):
                self.out['municipios'].append({'type': 'relation', 'id': r.id, 'tags': t, 'members': mem,
                                               'bounds': {'minlat': a0, 'minlon': o0, 'maxlat': a1, 'maxlon': o1}})
            c = {'type': 'relation', 'id': r.id, 'tags': t, 'center': {'lat': (a0 + a1) / 2, 'lon': (o0 + o1) / 2}}
            if eh_poi(t):
                self.out['pois'].append(c)
            if eh_endereco(t):
                self.out['enderecos_1'].append(c)


def main(pbf, pasta):
    p1 = Passo1()
    p1.apply_file(pbf)
    p2 = Passo2(p1)
    p2.apply_file(pbf, locations=True, idx='flex_mem')
    p2.out['radares'] += list(p2.nos_rel.values())  # nos dos membros (o "out skel" do Overpass)
    os.makedirs(pasta, exist_ok=True)
    for nome, els in p2.out.items():
        with open(os.path.join(pasta, nome + '.json'), 'w', encoding='utf-8') as f:
            json.dump({'version': 0.6, 'generator': 'osm_para_json.py', 'elements': els}, f, ensure_ascii=False)
        print(nome, len(els))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
