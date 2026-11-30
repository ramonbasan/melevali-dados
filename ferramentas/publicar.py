"""Publica uma nova versao dos dados: so os pacotes que mudaram vao para o Release novo; os outros
continuam apontando para o Release onde ja estao. Assina o manifesto (ECDSA P-256, SHA-256).

Uso: python publicar.py PASTA_PACOTES CHAVE_PRIVADA.pem
  PASTA_PACOTES: arquivos gerados (grande-sp.pmtiles, grande-sp-busca.db, grande-sp-radares.bin,
                 grande-sp-limites.bin); os que faltarem ficam como estao.
Precisa: gh (logado com GH_TOKEN), openssl. Repositorio: GITHUB_REPOSITORY (padrao ramonbasan/melevali-dados).
"""
import datetime
import hashlib
import json
import os
import subprocess
import sys
import urllib.request

REPO = os.environ.get('GITHUB_REPOSITORY', 'ramonbasan/melevali-dados')
MANIFESTO = 'https://github.com/%s/releases/latest/download/manifesto.json' % REPO
ARQ = {'mapa': 'grande-sp.pmtiles', 'busca': 'grande-sp-busca.db', 'radares': 'grande-sp-radares.bin', 'limites': 'grande-sp-limites.bin'}
MINIMO = {'mapa': 30_000_000, 'busca': 20_000_000, 'radares': 6_000, 'limites': 500_000}  # trava contra dado quebrado


def sha256(f):
    h = hashlib.sha256()
    with open(f, 'rb') as a:
        for b in iter(lambda: a.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def gh(*args):
    return subprocess.run(['gh', *args, '-R', REPO], check=True, capture_output=True, text=True).stdout


def main(pasta, chave):
    atual = json.load(urllib.request.urlopen(MANIFESTO))
    hoje = datetime.date.today().isoformat()
    existentes = set(gh('release', 'list', '--limit', '100', '--json', 'tagName', '--jq', '.[].tagName').split())
    tag = 'dados-' + hoje
    n = 2
    while tag in existentes:
        tag = 'dados-%s-%d' % (hoje, n); n += 1

    reg = next(r for r in atual['regioes'] if r['id'] == 'grande-sp')
    subir, mudou = [], []
    for pc in reg['pacotes']:
        f = os.path.join(pasta, pc['arquivo'])
        if not os.path.exists(f):
            continue
        tam = os.path.getsize(f)
        if tam < MINIMO[pc['tipo']]:
            sys.exit('%s pequeno demais (%d bytes): algo deu errado, nada foi publicado' % (pc['arquivo'], tam))
        s = sha256(f)
        if s == pc['sha256']:
            continue
        pc.update(url='https://github.com/%s/releases/download/%s/%s' % (REPO, tag, pc['arquivo']), bytes=tam, sha256=s, versao=hoje)
        subir.append(f); mudou.append(pc['tipo'])
    if not subir:
        print('nada mudou: sem Release novo')
        return

    atual['gerado'] = hoje
    os.makedirs('saida', exist_ok=True)
    m = os.path.join('saida', 'manifesto.json')
    with open(m, 'w', encoding='utf-8') as a:
        json.dump(atual, a, ensure_ascii=False, indent=1)
    subprocess.run(['openssl', 'dgst', '-sha256', '-sign', chave, '-out', m + '.sig', m], check=True)

    nomes = {'mapa': 'mapa', 'busca': 'busca', 'radares': 'radares', 'limites': 'limites de velocidade'}
    gh('release', 'create', tag, *subir, m, m + '.sig', '--title', 'Dados %s — Grande São Paulo' % hoje,
       '--notes', 'Atualizado: %s. Dados © colaboradores do OpenStreetMap, ODbL.' % ', '.join(nomes[t] for t in mudou))
    print('publicado', tag, mudou)

    # limpa Releases que o manifesto novo nao usa mais (guarda o anterior, para quem estiver no meio de um download)
    usados = {pc['url'].split('/download/')[1].split('/')[0] for pc in reg['pacotes']}
    ordem = gh('release', 'list', '--limit', '100', '--json', 'tagName,createdAt', '--jq', 'sort_by(.createdAt) | reverse | .[].tagName').split()
    for t in ordem[2:]:
        if t not in usados:
            gh('release', 'delete', t, '--yes', '--cleanup-tag')
            print('removido', t)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
