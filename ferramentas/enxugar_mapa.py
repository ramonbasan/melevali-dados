"""Mede e remove camadas do mapa offline (PMTiles com vector tiles MVT).

Uso:
  python enxugar_mapa.py ENTRADA.pmtiles                       # so mede: tamanho de cada camada
  python enxugar_mapa.py ENTRADA.pmtiles SAIDA.pmtiles buildings [outra ...]   # gera sem essas camadas

Precisa do pacote 'pmtiles' (pip install pmtiles). As camadas sao removidas direto no protobuf
do tile (sem decodificar as feicoes), entao o resto do mapa fica identico.
"""
import gzip
import sys
from collections import defaultdict

from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, zxy_to_tileid
from pmtiles.writer import Writer


def varint(b, i):
    r = s = 0
    while True:
        x = b[i]; i += 1
        r |= (x & 0x7F) << s
        if x < 0x80:
            return r, i
        s += 7


def campos(b):
    """Campos de nivel de cima de uma mensagem protobuf: (numero, tipo, ini, fim, valor_ini)."""
    i = 0
    while i < len(b):
        ini = i
        k, i = varint(b, i)
        n, t = k >> 3, k & 7
        if t == 0:
            _, i = varint(b, i); v = None
        elif t == 1:
            i += 8; v = None
        elif t == 5:
            i += 4; v = None
        elif t == 2:
            L, i = varint(b, i); v = i; i += L
        else:
            raise ValueError('tipo protobuf %d' % t)
        yield n, t, ini, i, v


def nome_camada(b, v, fim):
    for n, t, _, f, vi in campos(b[v:fim]):
        if n == 1 and t == 2:
            return b[v:fim][vi:f].decode('utf-8')
    return '?'


def main():
    ent = sys.argv[1]
    sai = sys.argv[2] if len(sys.argv) > 2 else None
    tirar = set(sys.argv[3:])
    with open(ent, 'rb') as f:
        src = MmapSource(f)
        r = Reader(src)
        hdr, meta = r.header(), r.metadata()
        gz = hdr['tile_compression'] == Compression.GZIP
        por_camada = defaultdict(int)
        por_zoom = defaultdict(int)
        total = 0
        saida = open(sai, 'wb') if sai else None
        w = Writer(saida) if saida else None
        for (z, x, y), dado in all_tiles(src):
            bruto = gzip.decompress(dado) if gz else dado
            novo = bytearray()
            for n, t, ini, fim, v in campos(bruto):
                if n == 3 and t == 2:
                    nm = nome_camada(bruto, v, fim)
                    por_camada[nm] += fim - ini
                    if nm in tirar:
                        continue
                novo += bruto[ini:fim]
            total += len(dado)
            por_zoom[z] += len(dado)
            if w:
                if novo:
                    out = gzip.compress(bytes(novo), 9) if gz else bytes(novo)
                    w.write_tile(zxy_to_tileid(z, x, y), out)
        bruto_total = sum(por_camada.values())
        print('tiles (comprimido): %.1f MB' % (total / 1e6))
        print('camadas (sem compressao, %.1f MB):' % (bruto_total / 1e6))
        for nm, v in sorted(por_camada.items(), key=lambda x: -x[1]):
            print('  %-12s %7.1f MB  %4.1f%%' % (nm, v / 1e6, 100 * v / bruto_total))
        print('por zoom (comprimido):', ', '.join('z%d %.1f' % (z, v / 1e6) for z, v in sorted(por_zoom.items())))
        if w:
            if 'vector_layers' in meta:
                meta['vector_layers'] = [l for l in meta['vector_layers'] if l.get('id') not in tirar]
            w.finalize(hdr, meta)
            saida.close()
            import os
            print('gerado %s: %.1f MB' % (sai, os.path.getsize(sai) / 1e6))


if __name__ == '__main__':
    main()
