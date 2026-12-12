"""API BuscaWeb INPI: consulta ao vivo, dados, peticoes, publicacoes e imagem Base64.
Instalacao: python -m pip install fastapi uvicorn httpx beautifulsoup4
Execucao: python -m uvicorn inpi_api_completa:app --reload
"""
import base64
import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException

BASE = 'https://busca.inpi.gov.br'
LOGIN = BASE + '/pePI/servlet/LoginController'
MARCAS = BASE + '/pePI/servlet/MarcasServletController'
FORM = BASE + '/pePI/jsp/marcas/Pesquisa_num_processo.jsp'
LOGO_PATH = '/pePI/servlet/LogoMarcasServletController'
app = FastAPI(title='Consulta de Marcas INPI - BuscaWeb', version='1.0')


def text(node):
    return ' '.join(node.stripped_strings) if node else ''


def visible(cell):
    if not cell:
        return ''
    copy = BeautifulSoup(str(cell), 'html.parser')
    for el in copy.find_all(['div', 'script']):
        el.decompose()
    return text(copy)


def date(value):
    m = re.search(r'(\d{2})/(\d{2})/(\d{4})', value or '')
    return f'{m[3]}-{m[2]}-{m[1]}' if m else None


def block(soup, ident):
    tag = soup.find(id=ident)
    return tag.find_parent(class_='accordion-item') if tag else None


def section_rows(soup, ident):
    b = block(soup, ident)
    content = b.find(class_='accordion-content') if b else None
    table = content.find('table') if content else None
    if not table:
        return []
    tbody = table.find('tbody')
    return (tbody or table).find_all('tr', recursive=False)


def basic_field(soup, name):
    for tr in soup.find_all('tr'):
        cells = tr.find_all('td', recursive=False)
        if len(cells) == 2 and visible(cells[0]).rstrip(':').casefold() == name.casefold():
            return visible(cells[1]) or None
    return None


def petitions(soup):
    items = []
    for row in section_rows(soup, 'accordion-1'):
        c = row.find_all('td', recursive=False)
        if len(c) < 7 or not re.fullmatch(r'\d{8,}', visible(c[1])):
            continue
        code = visible(c[5])
        tip = c[5].find('div', id=code) if code else None
        desc = text(tip) if tip else ''
        desc = re.sub(r'^Descrição do Serviço\s*' + re.escape(code) + r'\s*', '', desc, flags=re.I)
        items.append({'protocolo': visible(c[1]), 'data': date(visible(c[2])),
                      'codigo_servico': code, 'descricao_servico': desc or None,
                      'cliente': visible(c[6]) or None})
    return items


def publications(soup):
    items = []
    for row in section_rows(soup, 'accordion-2'):
        c = row.find_all('td', recursive=False)
        if len(c) < 6 or not re.fullmatch(r'\d{3,5}', visible(c[0])):
            continue
        fields = {}
        for label in c[5].find_all('b'):
            key = text(label).rstrip(':')
            pieces = []
            for sibling in label.next_siblings:
                if getattr(sibling, 'name', None) in ('b', 'br'):
                    break
                pieces.append(sibling.get_text(' ', strip=True) if hasattr(sibling, 'get_text') else str(sibling))
            value = ' '.join(' '.join(pieces).split())
            if key and value:
                fields[key] = value
        items.append({'rpi': visible(c[0]), 'data': date(visible(c[1])),
                      'despacho': visible(c[2]), 'complemento': text(c[5]) or None,
                      'campos_complemento': fields})
    return items


def classify(pets, pubs):
    names = {'oposicao': ('oposição', 'oposicao'), 'recurso': ('recurso',),
             'nulidade': ('nulidade',), 'caducidade': ('caducidade',),
             'transferencia': ('transferência', 'transferencia'),
             'deferimento': ('deferimento',), 'indeferimento': ('indeferimento',),
             'exigencia': ('exigência', 'exigencia'), 'concessao': ('concessão', 'concessao')}
    out = {}
    for name, terms in names.items():
        evidence = []
        for p in pubs:
            s = p['despacho'].casefold()
            if name == 'oposicao' and 'publicação de pedido' in s:
                continue
            if name == 'deferimento' and 'indeferimento' in s:
                continue
            if any(t in s for t in terms):
                evidence.append({'origem': 'publicacao', 'rpi': p['rpi'], 'data': p['data'], 'descricao': p['despacho']})
        for p in pets:
            s = (p['descricao_servico'] or '').casefold()
            if any(t in s for t in terms):
                evidence.append({'origem': 'peticao', 'protocolo': p['protocolo'], 'data': p['data'],
                                 'observacao': 'Indicio de servico, nao necessariamente decisao ou procedimento confirmado.'})
        out[name] = {'identificada': bool(evidence), 'evidencias': evidence}
    return out


def extract_image(client, soup, detail_url, presentation):
    empty = {'disponivel': False, 'mime_type': None, 'base64': None}
    if (presentation or '').casefold().strip() == 'nominativa':
        return {**empty, 'status': 'nao_se_aplica'}
    urls = []
    for img in soup.select('img[src]'):
        u = urljoin(detail_url, img['src'])
        parsed = urlparse(u)
        query = parse_qs(parsed.query)
        if (parsed.scheme == 'https' and parsed.hostname == 'busca.inpi.gov.br'
                and parsed.path == LOGO_PATH and query.get('Action') == ['image']
                and query.get('codProcesso', [''])[0].isdigit()):
            if u not in urls:
                urls.append(u)
    if not urls:
        return {**empty, 'status': 'url_nao_identificada'}
    images = []
    for u in urls:
        try:
            with client.stream('GET', u, headers={'Referer': detail_url}, timeout=30) as r:
                r.raise_for_status()
                chunks, total = [], 0
                for chunk in r.iter_bytes():
                    total += len(chunk)
                    if total > 8 * 1024 * 1024:
                        raise ValueError('imagem excede limite de 8MB')
                    chunks.append(chunk)
                data = b''.join(chunks)
            if data.startswith(b'\x89PNG\r\n\x1a\n'):
                mime = 'image/png'
            elif data.startswith(b'\xff\xd8\xff'):
                mime = 'image/jpeg'
            elif data.startswith((b'GIF87a', b'GIF89a')):
                mime = 'image/gif'
            elif data.startswith(b'RIFF') and data[8:12] == b'WEBP':
                mime = 'image/webp'
            else:
                continue
            images.append({'mime_type': mime, 'base64': base64.b64encode(data).decode('ascii'),
                           'sha256_imagem': hashlib.sha256(data).hexdigest(),
                           'tamanho_bytes': len(data), 'url_origem': u})
        except (httpx.HTTPError, ValueError):
            continue
    if not images:
        return {**empty, 'status': 'nao_recuperada'}
    return {'disponivel': True, 'status': 'recuperada', 'mime_type': images[0]['mime_type'],
            'base64': images[0]['base64'],
            'sha256_imagem': images[0]['sha256_imagem'], 'imagens': images}


def parse_detail(client, response, numero):
    soup = BeautifulSoup(response.content, 'html.parser', from_encoding='iso-8859-1')
    tag = soup.find('input', id='numeroProcesso')
    if not tag or tag.get('value', '').strip() != numero:
        raise ValueError('Ficha de detalhes nao corresponde ao processo pesquisado')
    classes = []
    for row in section_rows(soup, 'accordion-classe-nice'):
        c = row.find_all('td', recursive=False)
        if len(c) < 3:
            continue
        pop = c[2].find('div', id=re.compile('^especificacao'))
        cells = pop.find_all('td') if pop else []
        classes.append({'classe': visible(c[0]), 'situacao': visible(c[1]),
                        'especificacao': text(cells[-1]) if cells else visible(c[2])})
    def names(ident):
        out = []
        for row in section_rows(soup, ident):
            c = row.find_all('td', recursive=False)
            if len(c) >= 2 and visible(c[1]):
                out.append(visible(c[1]))
        return out
    dates = []
    for row in section_rows(soup, 'accordion-datas'):
        cells = row.find_all(['td', 'th'], recursive=False)
        if len(cells) >= 3:
            dates = [date(visible(x)) for x in cells[:3]]
            break
    dates += [None] * (3 - len(dates))
    pets, pubs = petitions(soup), publications(soup)
    timeline = ([{'tipo': 'peticao', 'data': p['data'], 'descricao': p['descricao_servico'], 'protocolo': p['protocolo']} for p in pets]
                + [{'tipo': 'publicacao', 'data': p['data'], 'descricao': p['despacho'], 'rpi': p['rpi'], 'complemento': p['complemento']} for p in pubs])
    timeline.sort(key=lambda x: (x['data'] or '9999-99-99', x['tipo']))
    footer = text(soup.find('table', class_='fundoportal'))
    updated = re.search(r'Dados atualizados até\s*(\d{2}/\d{2}/\d{4})\s*-\s*Nº da Revista:\s*(\d+)', footer)
    presentation = basic_field(soup, 'Apresentação')
    return {
        'numero_processo': numero,
        'cod_pedido': (soup.find('input', id='CodPedido') or {}).get('value'),
        'marca': basic_field(soup, 'Marca'), 'situacao': basic_field(soup, 'Situação'),
        'apresentacao': presentation, 'natureza': basic_field(soup, 'Natureza'),
        'titulares': names('accordion-titulares'),
        'representantes': names('accordion-representantes'),
        'classes_nice': classes,
        'datas': {'deposito': dates[0], 'concessao': dates[1], 'vigencia': dates[2]},
        'peticoes': pets, 'publicacoes': pubs, 'ocorrencias': classify(pets, pubs),
        'linha_do_tempo': timeline,
        'imagem': extract_image(client, soup, str(response.url), presentation),
        'fonte': {'sistema': 'BuscaWeb/pePI', 'url_detalhes': str(response.url),
                  'dados_atualizados_ate': date(updated[1]) if updated else None,
                  'rpi_atualizacao': updated[2] if updated else None,
                  'consultado_em_utc': datetime.now(timezone.utc).isoformat()},
        'avisos': ['Ocorrencias sao indicios por palavras-chave, sujeitos a verificacao.',
                   'Ausencia de evento na ficha nao comprova inexistencia.']
    }


def consultar(numero):
    if not re.fullmatch(r'[0-9]{9}', numero):
        raise ValueError('O processo deve ter exatamente 9 digitos')
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        client.get(BASE + '/pePI/').raise_for_status()
        client.post(LOGIN, data={'T_Login': '', 'T_Senha': '', 'action': 'login', 'Usuario': ''}).raise_for_status()
        client.get(FORM).raise_for_status()
        response = client.post(MARCAS, data={
            'NumPedido': numero, 'NumGRU': '', 'NumProtocolo': '',
            'NumInscricaoInternacional': '', 'botao': ' pesquisar »',
            'Action': 'searchMarca', 'tipoPesquisa': 'BY_NUM_PROC'},
            headers={'Referer': FORM})
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'html.parser', from_encoding='iso-8859-1')
        code = None
        for a in soup.find_all('a', href=True):
            if text(a) == numero:
                q = parse_qs(urlparse(a['href']).query)
                if q.get('Action') == ['detail']:
                    code = q.get('CodPedido', [None])[0]
                    break
        if not code:
            raise LookupError('Processo nao encontrado ou sessao anonima invalida')
        detail = client.get(MARCAS, params={'Action': 'detail', 'CodPedido': code})
        detail.raise_for_status()
        return parse_detail(client, detail, numero)


@app.get('/api/inpi/marcas/{numero_processo}')
def consultar_marca(numero_processo: str):
    try:
        return consultar(numero_processo)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail='Erro ao consultar o BuscaWeb do INPI')
