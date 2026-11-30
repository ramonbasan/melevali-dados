"""Tira do mapa offline as feicoes que o estilo do app nao desenha (por tipo, dentro das camadas).

Uso:
  python filtrar_mapa.py ENTRADA.pmtiles SAIDA.pmtiles

Mantem so os tipos (kind / kind_detail) que estilo.json e estilo_neon.json usam. Se o estilo passar a
desenhar um tipo novo, acrescente aqui. As feicoes sao removidas direto no protobuf do tile, sem
decodificar a geometria, entao o que fica e identico ao original.
"""
import gzip
import os
import sys

from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, zxy_to_tileid
from pmtiles.writer import Writer

from enxugar_mapa import campos, varint

# camada -> {kind: None (todos os detalhes) ou conjunto de kind_detail aceitos}
MANTER = {
    'landuse': {k: None for k in ('park', 'forest', 'wood', 'nature_reserve', 'grass', 'garden', 'golf_course', 'cemetery')},
    'roads': {'minor_road': None, 'other': None, 'major_road': None, 'highway': None,
              'rail': None,            # ferrovia
              'path': {'track'}},      # so estrada de terra; calcadas e trilhas a pe saem
}


def _packed(b):
    i, out = 0, []
    while i < len(b):
        v, i = varint(b, i)
        out.append(v)
    return out


def _varint_bytes(n):
    out = bytearray()
    while True:
        x = n & 0x7F
        n >>= 7
        if n:
            out.append(x | 0x80)
        else:
            out.append(x)
            return bytes(out)


def _filtrar_camada(L):
    """Recebe o corpo de uma camada MVT; devolve o corpo filtrado, o original, ou None se ficar vazia."""
    nome, keys, vals = None, [], []
    for n, t, ini, fim, v in campos(L):
        if n == 1:
            nome = L[v:fim].decode('utf-8')
        elif n == 3:
            keys.append(L[v:fim].decode('utf-8'))
        elif n == 4:
            s = None
            for n2, t2, i2, f2, v2 in campos(L[v:fim]):
                if n2 == 1:
                    s = L[v:fim][v2:f2].decode('utf-8')
            vals.append(s)
    regra = MANTER.get(nome)
    if regra is None:
        return L
    ki = keys.index('kind') if 'kind' in keys else -1
    kd = keys.index('kind_detail') if 'kind_detail' in keys else -1
    corpo, n_feicoes = bytearray(), 0
    for n, t, ini, fim, v in campos(L):
        if n == 2:
            kind = det = None
            F = L[v:fim]
            for n2, t2, i2, f2, v2 in campos(F):
                if n2 == 2:
                    tg = _packed(F[v2:f2])
                    for a in range(0, len(tg) - 1, 2):
                        if tg[a] == ki:
                            kind = vals[tg[a + 1]]
                        elif tg[a] == kd:
                            det = vals[tg[a + 1]]
            if kind not in regra or (regra[kind] is not None and det not in regra[kind]):
                continue
            n_feicoes += 1
        corpo += L[ini:fim]
    return bytes(corpo) if n_feicoes else None


def main():
    ent, sai = sys.argv[1], sys.argv[2]
    with open(ent, 'rb') as f, open(sai, 'wb') as out:
        src = MmapSource(f)
        r = Reader(src)
        hdr, meta = r.header(), r.metadata()
        gz = hdr['tile_compression'] == Compression.GZIP
        w = Writer(out)
        for (z, x, y), dado in all_tiles(src):
            bruto = gzip.decompress(dado) if gz else dado
            novo = bytearray()
            for n, t, ini, fim, v in campos(bruto):
                if n != 3:
                    novo += bruto[ini:fim]
                    continue
                camada = _filtrar_camada(bruto[v:fim])
                if camada is not None:
                    novo += b'\x1a' + _varint_bytes(len(camada)) + camada
            if novo:
                w.write_tile(zxy_to_tileid(z, x, y), gzip.compress(bytes(novo), 9) if gz else bytes(novo))
        w.finalize(hdr, meta)
    print('%s: %.1f MB -> %s: %.1f MB' % (ent, os.path.getsize(ent) / 1e6, sai, os.path.getsize(sai) / 1e6))


if __name__ == '__main__':
    main()
