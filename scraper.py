import html
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

CANAIS = [
    "terabyteshopoficial", "mpromotech", "cupomonline", "tecnoarthardware",
    "ofertasdecomputador", "placasdevideotecnoart", "promosgerall",
    "cuponsjersu", "ofertaskabum", "pichauofertas", "cupons_desconto",
    "promocoesdehardware", "ofertahardware",
]
MODELO = "gemini-2.5-flash-lite"  # troque aqui se o Google aposentar o modelo
ARQ_OFERTAS = "data/ofertas.json"
ARQ_VISTOS = "data/vistos.json"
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
- caracteristicas: lista de até 4 itens curtos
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
        json.dump(dados, f, ensure_ascii=False)


def baixar(canal):
    req = urllib.request.Request(
        f"https://t.me/s/{canal}", headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        pagina = r.read().decode("utf-8", "ignore")
    msgs = []
    for bloco in pagina.split('data-post="')[1:]:
        pid = bloco.split('"', 1)[0]
        m = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', bloco, re.S)
        if not m:
            continue
        bruto = m.group(1)
        links = re.findall(r'href="([^"]+)"', bruto)
        limpo = re.sub(r"<br\s*/?>", "\n", bruto)
        texto = html.unescape(re.sub(r"<[^>]+>", " ", limpo)).strip()
        t = re.search(r'datetime="([^"]+)"', bloco)
        msgs.append({
            "id": pid,
            "canal": canal,
            "data": t.group(1) if t else "",
            "texto": texto[:700],
            "links": [html.unescape(l) for l in links
                      if l.startswith("http") and "t.me" not in l][:3],
        })
    return msgs


def extrair(lote):
    entrada = json.dumps(
        [{"id": m["id"], "texto": m["texto"]} for m in lote], ensure_ascii=False)
    corpo = {
        "contents": [{"parts": [{"text": PROMPT + "\n\n" + entrada}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "maxOutputTokens": 8000,
        },
    }
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           f"{MODELO}:generateContent")
    for tentativa in range(3):
        req = urllib.request.Request(
            url,
            data=json.dumps(corpo).encode(),
            headers={
                "x-goog-api-key": os.environ["GEMINI_API_KEY"],
                "content-type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                resp = json.load(r)
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and tentativa < 2:
                time.sleep(30 * (tentativa + 1))
                continue
            raise
    partes = resp["candidates"][0]["content"]["parts"]
    txt = "".join(p.get("text", "") for p in partes).strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip()
    return json.loads(txt)


def main():
    ofertas = ler(ARQ_OFERTAS, [])
    lista_vistos = ler(ARQ_VISTOS, [])
    vistos = set(lista_vistos)

    novas = []
    for canal in CANAIS:
        try:
            msgs = baixar(canal)
            if not msgs:
                print("Sem mensagens (página pública desativada?):", canal)
                continue
            novas += [m for m in msgs if m["id"] not in vistos]
        except Exception as e:
            print("Erro no canal", canal, e)
    print(len(novas), "mensagens novas")

    por_id = {m["id"]: m for m in novas}
    for i in range(0, len(novas), 15):
        try:
            for o in extrair(novas[i:i + 15]):
                m = por_id.get(o.get("id"))
                if not m:
                    continue
                lista_vistos.append(m["id"])
                if o.get("oferta") and o.get("preco"):
                    o["canal"] = m["canal"]
                    o["data"] = m["data"]
                    o["link"] = m["links"][0] if m["links"] else None
                    ofertas.append(o)
        except Exception as e:
            print("Erro na IA", e)
            if "429" in str(e):
                print("Limite gratuito atingido; o resto fica para a próxima execução")
                break
        time.sleep(6)

    corte = (datetime.now(timezone.utc) - timedelta(days=DIAS_GUARDADOS)).isoformat()
    ofertas = [o for o in ofertas if o.get("data", "") >= corte]
    salvar(ARQ_OFERTAS, ofertas)
    salvar(ARQ_VISTOS, lista_vistos[-5000:])
    print(len(ofertas), "ofertas guardadas")


if __name__ == "__main__":
    main()
