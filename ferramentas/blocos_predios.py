"""Funde os predios de cada quarteirao num bloco so (mapa mais leve, mesma textura no escuro).

Uso: python blocos_predios.py ENTRADA.pmtiles SAIDA.pmtiles [folga_m] [simplifica_m]

Para cada tile, a camada 'buildings' vira um unico multipoligono: as casas sao unidas
(fechando frestas de ate ~folga_m metros) e o contorno e simplificado. As outras camadas
passam intactas. Precisa de: pmtiles, mapbox-vector-tile, shapely.
"""
import gzip
import os
import sys
from multiprocessing import Pool

import mapbox_vector_tile as mvt
from shapely.geometry import shape, mapping
from shapely.ops import unary_union
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, zxy_to_tileid
from pmtiles.writer import Writer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from enxugar_mapa import campos, nome_camada  # noqa: E402

FOLGA_M, SIMPL_M = 1.5, 1.0


def metros_por_unidade(z, extent=4096):
    # na latitude de SP (~23,5 S)
    return 40075016.7 * 0.917 / (2 ** z) / extent


def bloco(args):
    z, x, y, dado, gz = args
    bruto = gzip.decompress(dado) if gz else dado
    outros = bytearray()
    predios = None
    for n, t, ini, fim, v in campos(bruto):
        if n == 3 and t == 2 and nome_camada(bruto, v, fim) == 'buildings':
            predios = bruto[ini:fim]
        else:
            outros += bruto[ini:fim]
    if predios is None:
        return z, x, y, dado
    camada = mvt.decode(bytes(predios), default_options={'y_coord_down': True}).get('buildings')
    if not camada or not camada['features']:
        novo = bytes(outros)
    else:
        ext = camada.get('extent', 4096)
        u = metros_por_unidade(z, ext)
        folga, simpl = FOLGA_M / u, SIMPL_M / u
        formas = []
        for f in camada['features']:
            try:
                g = shape(f['geometry'])
                if not g.is_valid:
                    g = g.buffer(0)
                if not g.is_empty:
                    formas.append(g)
            except Exception:
                pass
        if not formas:
            novo = bytes(outros)
        else:
            g = unary_union([f.buffer(folga / 2, join_style=2) for f in formas]).buffer(-folga / 2, join_style=2)
            g = g.simplify(simpl, preserve_topology=False)
            if g.is_empty:
                novo = bytes(outros)
            else:
                enc = mvt.encode([{'name': 'buildings', 'extent': ext,
                                   'features': [{'geometry': g, 'properties': {}}]}],
                                 default_options={'y_coord_down': True, 'extents': ext})
                novo = bytes(outros) + enc
    return z, x, y, (gzip.compress(novo, 9) if gz else novo)


def main():
    global FOLGA_M, SIMPL_M
    ent, sai = sys.argv[1], sys.argv[2]
    if len(sys.argv) > 3: FOLGA_M = float(sys.argv[3])
    if len(sys.argv) > 4: SIMPL_M = float(sys.argv[4])
    with open(ent, 'rb') as f:
        src = MmapSource(f)
        r = Reader(src)
        hdr, meta = r.header(), r.metadata()
        gz = hdr['tile_compression'] == Compression.GZIP
        tarefas = [(z, x, y, d, gz) for (z, x, y), d in all_tiles(src)]
    print('tiles', len(tarefas))
    with open(sai, 'wb') as out, Pool() as pool:
        w = Writer(out)
        res = sorted(pool.map(bloco, tarefas, chunksize=32), key=lambda t: zxy_to_tileid(t[0], t[1], t[2]))
        for z, x, y, d in res:
            w.write_tile(zxy_to_tileid(z, x, y), d)
        w.finalize(hdr, meta)
    print('gerado %s: %.1f MB' % (sai, os.path.getsize(sai) / 1e6))


if __name__ == '__main__':
    main()
