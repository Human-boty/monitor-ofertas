import html
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

CANAIS_PADRAO = ["terabyteshopoficial", "mpromotech", "cupomonline", "tecnoarthardware", "ofertasdecomputador", "placasdevideotecnoart", "promosgerall", "cuponsjersu", "ofertaskabum", "pichauofertas", "cupons_desconto", "promocoesdehardware", "ofertahardware", "grape_tec", "ofertasadrenaline"]


def carregar_canais():
    lista = ler("canais.json", None)
    if isinstance(lista, list) and lista:
        return [str(c).strip().lstrip("@") for c in lista if str(c).strip()]
    return CANAIS_PADRAO


# O Google aposenta modelos com frequência. Por isso o script pergunta à API
# quais modelos existem e escolhe os mais novos "flash-lite" e "flash".
MODELO_PADRAO = "gemini-3.5-flash-lite"
ARQ_OFERTAS = "data/ofertas.json"
ARQ_VISTOS = "data/vistos.json"
ARQ_HIST = "data/historico.json"
ARQ_STATUS = "data/canais_status.json"
DIAS_HISTORICO = 190
MAX_OFERTAS = 4000
DIAS_GUARDADOS = 30

PROMPT = """Você extrai ofertas de mensagens de canais de promoção brasileiros.
Responda SOMENTE com um array JSON, sem texto extra, com um objeto por mensagem, na mesma ordem.
Campos de cada objeto:
- id: o mesmo id recebido
- oferta: true se for oferta de produto com preço; false para cupom solto, aviso ou spam
- produto: nome curto com marca e modelo
- chave: nome normalizado em minúsculas, sem acentos, só modelo e capacidade, para agrupar a mesma oferta em canais diferentes
- categoria: uma entre placa de vídeo, processador, placa-mãe, memória RAM, SSD/HD, fonte, gabinete, cooler, monitor, teclado, mouse, headset, notebook, celular, TV, outros
- preco: número em reais ou null
- preco_antigo: número em reais ou null
- desconto: percentual inteiro ou null
- loja: nome da loja ou null
- caracteristicas: lista de até 8 itens copiados fielmente do texto da mensagem (modelo, memória, barramento, recursos etc.); não invente nada
- cupom: texto do cupom ou null
Não invente dados que não estão na mensagem: use null."""


def ler(caminho, padrao):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return padrao


def salvar(caminho, dados):
    os.makedirs("data", exist_ok=True)
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, separators=(",", ":"))


def imagem(bloco):
    m = re.search(r"(?:photo_wrap|link_preview_image)[^>]*?background-image:url\(['\"]?([^'\")]+)", bloco, re.S)
    return html.unescape(m.group(1)) if m else None


def classificar_links(b):
    """Separa o link do produto dos links de cupom e de divulgação, pelo texto ao redor."""
    itens = []
    for m in re.finditer(r'<a [^>]*?href="([^"]+)"', b):
        url = html.unescape(m.group(1))
        if not url.startswith("http") or "t.me" in url:
            continue
        linhas = re.sub(r"<[^>]+>", " ", b[:m.start()]).split("\n")
        ctx = linhas[-1]
        if not ctx.strip():  # link sozinho na linha: o rótulo está na linha de cima
            ctx = next((x for x in reversed(linhas[:-1]) if x.strip()), "")
        if re.search(r"grupos?\b|canal|siga|participe|whatsapp|telegram|instagram|youtube|mais ofertas", ctx, re.I):
            tipo = "d"
        elif re.search(r"cupom|cupon|resgat|coupon", ctx, re.I):
            tipo = "c"
        else:
            tipo = "p"
        itens.append((url, tipo))
    prod = (next((u for u, t in itens if t == "p"), None)
            or next((u for u, t in itens if t != "d"), None)
            or (itens[0][0] if itens else None))
    cup = next((u for u, t in itens if t == "c" and u != prod), None)
    return prod, cup


def baixar(canal):
    req = urllib.request.Request(
        f"https://t.me/s/{canal}", headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        pagina = r.read().decode("utf-8", "ignore")
    msgs = []
    # Cada mensagem começa no atributo data-post, qualquer que seja a ordem das classes.
    for bloco in pagina.split('data-post="')[1:]:
        pid = bloco.split('"', 1)[0]
        # js-message_text é o texto da mensagem; o texto de resposta tem outra classe.
        m = re.search(r'js-message_text[^>]*>(.*?)</div>', bloco, re.S)
        if not m:
            continue
        bruto = m.group(1)
        links = re.findall(r'href="([^"]+)"', bruto)
        limpo = re.sub(r"<br\s*/?>", "\n", bruto)
        texto = html.unescape(re.sub(r"<[^>]+>", " ", limpo)).strip()
        t = re.search(r'datetime="([^"]+)"', bloco)
        prod, cup = classificar_links(limpo)
        msgs.append({
            "link": prod,
            "cupom_link": cup,
            "id": pid,
            "canal": canal,
            "data": t.group(1) if t else "",
            "texto": texto[:700],
            "imagem": imagem(bloco),
            "links": [html.unescape(l) for l in links
                      if l.startswith("http") and "t.me" not in l][:3],
        })
    return msgs


def versao(nome):
    n = re.search(r"gemini-(\d+)(?:\.(\d+))?-", nome)
    return (int(n.group(1)), int(n.group(2) or 0)) if n else (0, 0)


def escolher_modelos():
    """Lista os modelos disponíveis e devolve a ordem de tentativa."""
    try:
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
            headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            dados = json.load(r)
        nomes = [m["name"].replace("models/", "") for m in dados.get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
    except Exception as e:
        print("Não consegui listar os modelos:", e)
        return [MODELO_PADRAO]
    lite = sorted((n for n in nomes if re.fullmatch(r"gemini-\d+(\.\d+)?-flash-lite", n)),
                  key=versao, reverse=True)
    flash = sorted((n for n in nomes if re.fullmatch(r"gemini-\d+(\.\d+)?-flash", n)),
                   key=versao, reverse=True)
    escolha = lite[:2] + flash[:1]
    print("Modelos escolhidos:", escolha or [MODELO_PADRAO])
    return escolha or [MODELO_PADRAO]


def chamar(modelo, corpo):
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           f"{modelo}:generateContent")
    req = urllib.request.Request(
        url,
        data=json.dumps(corpo).encode(),
        headers={
            "x-goog-api-key": os.environ["GEMINI_API_KEY"],
            "content-type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def extrair(lote):
    entrada = json.dumps(
        [{"id": m["id"], "texto": m["texto"]} for m in lote], ensure_ascii=False)
    corpo = {
        "contents": [{"parts": [{"text": PROMPT + "\n\n" + entrada}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "maxOutputTokens": 16000,
        },
    }
    erro = None
    for modelo in MODELOS:
        try:
            resp = chamar(modelo, corpo)
            break
        except urllib.error.HTTPError as e:
            detalhe = e.read().decode("utf-8", "ignore")[:400]
            print(f"Gemini {modelo} -> HTTP {e.code}: {detalhe}")
            erro = e
            if e.code in (429, 503):
                time.sleep(20)
                continue
            if e.code == 404:
                continue
            raise
    else:
        raise erro
    partes = resp["candidates"][0]["content"]["parts"]
    txt = "".join(p.get("text", "") for p in partes).strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip()
    return json.loads(txt)


MODELOS = []


def numero(v):
    """Converte preços como 1999, "1.999,00" ou "R$ 1999" em número."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        t = re.sub(r"[^0-9,.]", "", v)
        if "," in t:
            t = t.replace(".", "").replace(",", ".")
        try:
            return float(t)
        except ValueError:
            return None
    return None


def chave_de(o):
    t = unicodedata.normalize("NFD", str(o.get("chave") or o.get("produto") or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", t)).strip()


def registrar(hist, o):
    k = chave_de(o)
    if not k or not isinstance(o.get("preco"), (int, float)) or not o.get("data"):
        return
    h = hist.setdefault(k, {"pontos": []})
    if o["data"] >= (h.get("ultima") or {}).get("data", ""):
        h["ultima"] = o
        h["produto"] = o.get("produto")
        h["categoria"] = o.get("categoria")
    p = [o["data"][:16], o["preco"], o["canal"], o.get("loja") or ""]
    if p not in h["pontos"]:
        h["pontos"].append(p)
        h["pontos"].sort(key=lambda p: (p[0], p[1]))
        del h["pontos"][:-400]


def main():
    global MODELOS
    if not os.environ.get("GEMINI_API_KEY"):
        raise SystemExit("Falta o secret GEMINI_API_KEY no repositório.")
    MODELOS = escolher_modelos()
    agora = datetime.now(timezone.utc)
    ofertas = ler(ARQ_OFERTAS, [])
    hist = ler(ARQ_HIST, {})
    lista_vistos = ler(ARQ_VISTOS, [])
    vistos = set(lista_vistos)

    novas, status, corrigir = [], {}, {}
    for canal in carregar_canais():
        try:
            msgs = baixar(canal)
            print(canal, "->", len(msgs), "mensagens lidas")
            status[canal] = {"lidas": len(msgs), "em": agora.isoformat()[:16]}
            for m in msgs:
                corrigir[m["id"]] = (m.get("link"), m.get("cupom_link"))
            novas += [m for m in msgs if m["id"] not in vistos]
        except Exception as e:
            print("Erro no canal", canal, e)
            status[canal] = {"lidas": 0, "erro": str(e)[:80]}
    print(len(novas), "mensagens novas")

    for o in ofertas:
        o["preco"] = numero(o.get("preco"))
        o["preco_antigo"] = numero(o.get("preco_antigo"))
        o["chave"] = chave_de(o)
    ofertas = [o for o in ofertas if o.get("preco")]
    # conserta o link das ofertas antigas que ainda aparecem nas páginas dos canais
    for o in ofertas + [h.get("ultima") or {} for h in hist.values()]:
        c = corrigir.get(o.get("id"))
        if c and c[0]:
            o["link"], o["cupom_link"] = c
    if not hist:
        for o in ofertas:
            registrar(hist, o)

    por_id = {m["id"]: m for m in novas}
    for i in range(0, len(novas), 12):
        try:
            for o in extrair(novas[i:i + 12]):
                m = por_id.get(o.get("id"))
                if not m:
                    continue
                lista_vistos.append(m["id"])
                o["preco"] = numero(o.get("preco"))
                o["preco_antigo"] = numero(o.get("preco_antigo"))
                if o.get("oferta") and o.get("preco"):
                    o["canal"] = m["canal"]
                    o["data"] = m["data"]
                    o["link"] = m.get("link") or (m["links"][0] if m["links"] else None)
                    o["cupom_link"] = m.get("cupom_link")
                    o["imagem"] = m.get("imagem")
                    o["chave"] = chave_de(o)
                    ofertas.append(o)
                    registrar(hist, o)
        except Exception as e:
            print("Erro na IA:", repr(e))
            if "404" in str(e):
                print("Nenhum modelo disponível; parando esta rodada")
                break
            if "429" in str(e):
                print("Limite gratuito atingido; o resto fica para a próxima execução")
                break
        time.sleep(6)

    corte = (agora - timedelta(days=DIAS_GUARDADOS)).isoformat()
    ofertas = [o for o in ofertas if o.get("data", "") >= corte]
    ofertas.sort(key=lambda o: o.get("data", ""), reverse=True)
    corte_h = (agora - timedelta(days=DIAS_HISTORICO)).isoformat()[:16]
    for k in list(hist):
        hist[k]["pontos"] = [p for p in hist[k]["pontos"] if p[0] >= corte_h]
        if not hist[k]["pontos"]:
            del hist[k]
    salvar(ARQ_OFERTAS, ofertas[:MAX_OFERTAS])
    salvar(ARQ_HIST, hist)
    salvar(ARQ_STATUS, status)
    salvar(ARQ_VISTOS, lista_vistos[-5000:])
    print(len(ofertas), "ofertas e", len(hist), "produtos no histórico")


if __name__ == "__main__":
    main()
