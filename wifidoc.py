#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Diagnostico Wi-Fi - motor de sondagem e servidor local.

Funciona no macOS e no Windows 10/11, em qualquer rede Wi-Fi a que a
maquina estiver conectada: detecta sozinho a interface, o gateway, a
sub-rede e os canais vizinhos.

Somente biblioteca padrao. Nenhum dado seu sai da maquina: os testes de
velocidade baixam arquivos publicos de teste e, na medicao de upload,
enviam bytes zerados que o servidor descarta.

Uso:
    python3 wifidoc.py              # abre a interface no navegador
    python3 wifidoc.py --cli        # roda no terminal e imprime o laudo
    python3 wifidoc.py --cli --full # versao completa no terminal
    python3 wifidoc.py --mapa       # mapeia a casa comodo a comodo
    python3 wifidoc.py --autoteste  # despeja a saida crua dos comandos do sistema
    python3 wifidoc.py --monitor 120 --minutes 300   # monitor de longa duracao
"""

import json
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "2.2"
AQUI = os.path.dirname(os.path.abspath(__file__))


def pasta_saida():
    """Onde gravar laudos e CSVs. Dentro de um .app (ou de um DMG montado) a
    pasta do programa e somente leitura, entao cai para a pasta do usuario."""
    if os.access(AQUI, os.W_OK) and ".app/Contents" not in AQUI:
        return AQUI
    for cand in (os.path.expanduser("~/Documents"), os.path.expanduser("~/Desktop"),
                 os.path.expanduser("~")):
        destino = os.path.join(cand, "Diagnostico Wi-Fi")
        try:
            if not os.path.isdir(destino):
                os.makedirs(destino)
            if os.access(destino, os.W_OK):
                return destino
        except Exception:
            continue
    return os.path.expanduser("~")


def pasta_dados():
    """Onde guardar o que o APP precisa RELER depois: historico e o estado das
    correcoes.

    Nao pode ser ~/Documents. O macOS protege Documentos, Mesa e Downloads: um
    app sem permissao consegue CRIAR arquivo la, mas `os.listdir` devolve
    PermissionError. O efeito era silencioso e grave - o historico parecia
    sempre vazio e toda medicao se dizia "a primeira nesta rede", justamente
    no recurso que existe para comparar antes e depois.

    ~/Library/Application Support nao e protegida e e o lugar padrao do
    sistema para dados de aplicativo. A pasta e checada por LISTAGEM, nao por
    permissao de escrita: era exatamente essa a diferenca que escapou."""
    if sys.platform.startswith("win"):
        base = (os.environ.get("LOCALAPPDATA")
                or os.path.expanduser("~\\AppData\\Local"))
    else:
        base = os.path.expanduser("~/Library/Application Support")
    cands = [os.path.join(base, "Diagnostico Wi-Fi")]
    if os.access(AQUI, os.W_OK) and ".app/Contents" not in AQUI:
        cands.insert(0, AQUI)          # rodando solto da pasta: tudo junto
    cands.append(SAIDA)
    for destino in cands:
        try:
            if not os.path.isdir(destino):
                os.makedirs(destino)
            os.listdir(destino)        # o teste que importa
            return destino
        except Exception:
            continue
    return SAIDA


SAIDA = pasta_saida()

# Servidores de teste de vazao. Varios de proposito: a licao mais importante
# do diagnóstico original foi que um único servidor pode ter rota ruim na
# operadora e fazer a conexão parecer dez vezes mais lenta do que e.
SERVIDORES = [
    ("OVH", "Franca", "https://proof.ovh.net/files/100Mb.dat"),
    ("Hetzner", "EUA", "https://ash-speed.hetzner.com/100MB.bin"),
    ("Cloudflare", "global", "https://speed.cloudflare.com/__down?bytes=50000000"),
]

# Upload tem um servidor só porque endpoints públicos que aceitem POST grande
# são raros: os espelhos de download da OVH e da Hetzner não aceitam, e as
# instancias publicas de LibreSpeed recusam corpo sem Content-Length. Por isso
# o laudo avisa que a leitura de subida vem de uma fonte única.
SERVIDOR_UPLOAD = ("Cloudflare", "global", "https://speed.cloudflare.com/__up")

RESOLVEDORES = [
    ("Cloudflare", "1.1.1.1"),
    ("Google", "8.8.8.8"),
    ("Quad9", "9.9.9.9"),
]

DOMINIOS_TESTE = [
    "globo.com", "uol.com.br", "mercadolivre.com.br",
    "ifood.com.br", "spotify.com", "tiktok.com",
]


# --------------------------------------------------------------------------
# utilidades
# --------------------------------------------------------------------------

def sh(cmd, timeout=20):
    """Roda um comando e devolve stdout como texto. Nunca levanta exceção.

    No Windows a saída raramente é UTF-8 (o console usa cp850 ou cp1252) e
    cada processo filho abriria uma janela preta piscando na tela, por isso
    a decodificação é tentada em várias páginas de código e o processo nasce
    sem console."""
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           if sys.platform.startswith("win") else 0)
        bruto = p.stdout or b""
        return _decodificar(bruto) if sys.platform.startswith("win") \
            else bruto.decode("utf-8", "replace")
    except Exception:
        return ""


def dbm_para_mw(d):
    return 10.0 ** (d / 10.0)


def mw_para_dbm(m):
    if m <= 0:
        return -120.0
    return 10.0 * math.log10(m)


def parse_ping(saida):
    """Extrai média, pico, jitter e perda de uma saída de ping."""
    r = {"media": None, "pico": None, "min": None, "jitter": None, "perda": None}
    m = re.search(r"([\d.]+)% packet loss", saida)
    if m:
        r["perda"] = float(m.group(1))
    m = re.search(r"round-trip min/avg/max/stddev = "
                  r"([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)", saida)
    if m:
        r["min"] = float(m.group(1))
        r["media"] = float(m.group(2))
        r["pico"] = float(m.group(3))
        r["jitter"] = float(m.group(4))
    return r


def medir_ping(host, count=30, intervalo=0.2, timeout=None):
    if timeout is None:
        timeout = int(count * intervalo) + 12
    saida = sh(["ping", "-c", str(count), "-i", str(intervalo), host], timeout=timeout)
    r = parse_ping(saida)
    r["host"] = host
    return r


def baixar(url, segundos):
    """Baixa de url por no máximo `segundos` e devolve Mbps alcançados."""
    saida = sh(["curl", "-s", "-o", "/dev/null", "-w", "%{speed_download}",
                "--max-time", str(segundos), url], timeout=segundos + 10)
    try:
        return round(float(saida.strip()) * 8 / 1e6, 2)
    except Exception:
        return 0.0


def enviar(url, segundos):
    """Mede upload transmitindo zeros por `segundos` e devolve Mbps.

    Fluxo continuo de /dev/zero em vez de um arquivo de tamanho fixo: assim a
    medicao dura sempre o mesmo tempo, seja a conexao de 2 ou de 200 Mbps. O
    curl sai com codigo 28 quando o --max-time corta, que e o esperado aqui,
    entao o codigo de saida e ignorado de proposito."""
    cmd = ["curl", "-s", "-o", "/dev/null", "-w", "%{speed_upload}",
           "--max-time", str(segundos), "-X", "POST",
           "-H", "Content-Type: application/octet-stream", "-T", "-", url]
    try:
        with open("/dev/zero", "rb") as zero:
            p = subprocess.run(cmd, stdin=zero, capture_output=True,
                               timeout=segundos + 12)
        return round(float((p.stdout or b"").decode().strip()) * 8 / 1e6, 2)
    except Exception:
        return 0.0


# --------------------------------------------------------------------------
# sondas
# --------------------------------------------------------------------------

def _airport_json():
    txt = sh(["system_profiler", "-json", "SPAirPortDataType"], timeout=30)
    try:
        return json.loads(txt)
    except Exception:
        return {}


def _iface_wifi(d):
    try:
        for i in d["SPAirPortDataType"][0]["spairport_airport_interfaces"]:
            if i.get("_name", "").startswith("en"):
                return i
    except Exception:
        pass
    return {}


def _parse_canal(s):
    """'11 (2GHz, 20MHz)' -> (11, '2.4GHz', 20)"""
    if not s:
        return (None, None, None)
    m = re.match(r"\s*(\d+)\s*\(\s*([\d.]+GHz)\s*,\s*(\d+)MHz", str(s))
    if not m:
        m2 = re.match(r"\s*(\d+)", str(s))
        return (int(m2.group(1)), None, None) if m2 else (None, None, None)
    banda = m.group(2)
    if banda == "2GHz":
        banda = "2.4GHz"
    return (int(m.group(1)), banda, int(m.group(3)))


def _parse_sinal(s):
    """'-61 dBm / -92 dBm' -> (-61, -92)"""
    if not s:
        return (None, None)
    nums = re.findall(r"(-?\d+)\s*dBm", str(s))
    if len(nums) >= 2:
        return (int(nums[0]), int(nums[1]))
    if len(nums) == 1:
        return (int(nums[0]), None)
    return (None, None)


def probe_link(amostras=6, pausa=1.5):
    """Qualidade do link atual, com varias amostras para nao cair na
    armadilha de medir um instante ruim e tratar como normal."""
    leituras = []
    base = {}
    for n in range(amostras):
        d = _airport_json()
        it = _iface_wifi(d)
        cur = it.get("spairport_current_network_information") or {}
        sig, noi = _parse_sinal(cur.get("spairport_signal_noise"))
        canal, banda, largura = _parse_canal(cur.get("spairport_network_channel"))
        if not base:
            base = {
                "interface": it.get("_name"),
                "ssid": cur.get("_name"),
                "phy": cur.get("spairport_network_phymode"),
                "canal": canal,
                "banda": banda,
                "largura": largura,
                "seguranca": (cur.get("spairport_security_mode") or "")
                             .replace("spairport_security_mode_", ""),
                "pais": cur.get("spairport_network_country_code"),
                "phy_suportado": it.get("spairport_supported_phymodes"),
                "conectado": "connected" in (it.get("spairport_status_information") or ""),
                # o macOS devolve "<redacted>" no lugar do nome de toda rede
                # para quem nao tem permissao de Localizacao
                "ssid_visivel": bool(cur.get("_name"))
                                and "redacted" not in str(cur.get("_name")).lower(),
            }
        if sig is not None:
            leituras.append({
                "sinal": sig,
                "ruido": noi,
                "snr": (sig - noi) if noi is not None else None,
                "taxa": cur.get("spairport_network_rate"),
                "mcs": cur.get("spairport_network_mcs"),
            })
        if n < amostras - 1:
            time.sleep(pausa)

    if not leituras:
        base["erro"] = "sem leitura de sinal (Wi-Fi desconectado?)"
        base["amostras"] = []
        return base

    sinais = [l["sinal"] for l in leituras]
    snrs = [l["snr"] for l in leituras if l["snr"] is not None]
    taxas = []
    for l in leituras:
        try:
            taxas.append(float(l["taxa"]))
        except Exception:
            pass
    base.update({
        "amostras": leituras,
        "sinal_medio": round(sum(sinais) / len(sinais), 1),
        "sinal_min": min(sinais),
        "sinal_max": max(sinais),
        "snr_medio": round(sum(snrs) / len(snrs), 1) if snrs else None,
        "taxa_max": max(taxas) if taxas else None,
        "taxa_min": min(taxas) if taxas else None,
        "veredito": classificar_sinal(sum(sinais) / len(sinais)),
    })
    return base


def radio_saudavel(link, lat):
    """O rádio está dando conta?

    Existe porque o Windows não expõe o piso de ruído e portanto não tem SNR.
    Antes, cada achado testava `snr >= 30` direto; sem SNR esse teste é falso
    e o app passaria a gritar "canal congestionado" em toda rede do Windows,
    mesmo nas boas. Aqui, quando falta SNR, a decisão recai sobre a força do
    sinal, que existe nos dois sistemas.

    Devolve (saudavel, como_sabemos)."""
    snr = link.get("snr_medio")
    sinal = link.get("sinal_medio")
    r = lat.get("roteador") or {}
    jit, perda = r.get("jitter"), r.get("perda")

    latencia_ok = ((jit is None or jit < 25) and (perda is None or perda < 1))
    if snr is not None:
        return (snr >= 30 and latencia_ok), "SNR de %s dB" % snr
    if sinal is not None:
        # -65 dBm é o limite entre "bom" e "fraco" na mesma régua do app
        return (sinal >= -65 and latencia_ok), "sinal de %s dBm" % sinal
    return False, "sem leitura"


def classificar_sinal(dbm):
    if dbm is None:
        return "desconhecido"
    if dbm >= -55:
        return "otimo"
    if dbm >= -65:
        return "bom"
    if dbm >= -72:
        return "fraco"
    return "ruim"


def probe_scan():
    """Vizinhos por canal e recomendação de canal, nas duas bandas."""
    d = _airport_json()
    it = _iface_wifi(d)
    cur = it.get("spairport_current_network_information") or {}
    meu_canal, _, _ = _parse_canal(cur.get("spairport_network_channel"))
    meu_sinal, _ = _parse_sinal(cur.get("spairport_signal_noise"))

    vizinhos = []
    for n in it.get("spairport_airport_other_local_wireless_networks") or []:
        canal, banda, largura = _parse_canal(n.get("spairport_network_channel"))
        sig, noi = _parse_sinal(n.get("spairport_signal_noise"))
        if canal is None or sig is None:
            continue
        vizinhos.append({
            "canal": canal, "banda": banda, "largura": largura,
            "sinal": sig, "phy": n.get("spairport_network_phymode"),
        })

    por_canal = {}
    for v in vizinhos:
        c = v["canal"]
        if c not in por_canal:
            por_canal[c] = {"banda": v["banda"], "quantos": 0, "mais_forte": -120}
        por_canal[c]["quantos"] += 1
        if v["sinal"] > por_canal[c]["mais_forte"]:
            por_canal[c]["mais_forte"] = v["sinal"]

    return {
        "meu_canal": meu_canal,
        "meu_sinal": meu_sinal,
        "vizinhos": sorted(vizinhos, key=lambda x: -x["sinal"]),
        "por_canal": {str(k): v for k, v in sorted(por_canal.items())},
        "recomendacao_24": recomendar_canal(vizinhos, "2.4GHz"),
        "recomendacao_5": recomendar_canal(vizinhos, "5GHz"),
    }


def recomendar_canal(vizinhos, banda):
    """Soma a potencia dos vizinhos, com peso pela sobreposicao de canal.
    Em 2.4GHz so 1, 6 e 11 nao se sobrepoem, por isso a escolha sai deles."""
    if banda == "2.4GHz":
        candidatos = [1, 6, 11]
        alcance = 5.0
    else:
        candidatos = sorted({v["canal"] for v in vizinhos if v["banda"] == "5GHz"}
                            | {36, 40, 44, 48, 149, 153, 157, 161})
        alcance = 1.0

    rel = [v for v in vizinhos if v["banda"] == banda]
    pontos = []
    for c in candidatos:
        soma = 0.0
        for v in rel:
            dist = abs(c - v["canal"])
            if banda == "5GHz":
                # em 5GHz a numeracao anda de 4 em 4 e a largura importa:
                # um vizinho de 80 MHz ocupa cerca de 8 números de canal
                larg = v.get("largura") or 20
                raio = max(4.0, (larg / 20.0) * 2.0)
            else:
                raio = alcance
            peso = max(0.0, 1.0 - dist / raio) if raio > 0 else (1.0 if dist == 0 else 0.0)
            if peso > 0:
                soma += dbm_para_mw(v["sinal"]) * peso
        pontos.append({
            "canal": c,
            "interferencia_dbm": round(mw_para_dbm(soma), 1) if soma > 0 else None,
            "vizinhos_relevantes": sum(
                1 for v in rel if abs(c - v["canal"]) < alcance or
                (alcance <= 1 and v["canal"] == c)),
        })
    pontos.sort(key=lambda p: (p["interferencia_dbm"] is not None,
                               p["interferencia_dbm"] if p["interferencia_dbm"] is not None else -999))
    return {"melhor": pontos[0]["canal"] if pontos else None,
            "detalhe": pontos, "banda": banda,
            "tem_vizinhos": len(rel) > 0}


def probe_network():
    """Interface, IP, gateway, DNS e sub-rede, descobertos sozinhos."""
    rota = sh(["route", "-n", "get", "default"], timeout=10)
    gw = None
    iface = None
    m = re.search(r"gateway:\s*([\d.]+)", rota)
    if m:
        gw = m.group(1)
    m = re.search(r"interface:\s*(\w+)", rota)
    if m:
        iface = m.group(1)

    ip = sh(["ipconfig", "getifaddr", iface or "en0"], timeout=10).strip() or None

    mascara = None
    if iface:
        cfg = sh(["ifconfig", iface], timeout=10)
        m = re.search(r"netmask\s+0x([0-9a-fA-F]+)", cfg)
        if m:
            v = int(m.group(1), 16)
            mascara = ".".join(str((v >> s) & 0xFF) for s in (24, 16, 8, 0))

    dns = []
    for linha in sh(["scutil", "--dns"], timeout=10).splitlines():
        m = re.search(r"nameserver\[\d+\]\s*:\s*(\S+)", linha)
        if m and m.group(1) not in dns:
            dns.append(m.group(1))

    prefixo = None
    if ip and mascara == "255.255.255.0":
        prefixo = ".".join(ip.split(".")[:3])

    # saltos iniciais, para ver onde a rede da operadora começa
    tr = sh(["traceroute", "-w", "1", "-q", "1", "-m", "6", "1.1.1.1"], timeout=45)
    saltos = []
    for linha in tr.splitlines()[1:]:
        m = re.match(r"\s*(\d+)\s+(\S+)\s+\(([\d.]+)\)\s+([\d.]+)\s*ms", linha)
        if m:
            saltos.append({"n": int(m.group(1)), "nome": m.group(2),
                           "ip": m.group(3), "ms": float(m.group(4))})
        else:
            m = re.match(r"\s*(\d+)\s+\*", linha)
            if m:
                saltos.append({"n": int(m.group(1)), "nome": "*", "ip": None, "ms": None})

    return {"interface": iface, "ip": ip, "gateway": gw, "mascara": mascara,
            "dns": dns, "prefixo": prefixo, "saltos": saltos,
            "dns_e_o_roteador": bool(gw and dns and dns[0] == gw)}


def probe_router(gateway):
    """Identifica o roteador pelos cabeçalhos HTTP. Nunca envia credenciais."""
    if not gateway:
        return {}
    achados = {}
    for esquema, porta in (("http", 80), ("http", 8080), ("https", 443)):
        url = "%s://%s%s" % (esquema, gateway, "" if porta in (80, 443) else ":%d" % porta)
        saida = sh(["curl", "-s", "-k", "-m", "6", "-D", "-", "-o", "/dev/null", "-L",
                    "-w", "\nURL_FINAL:%{url_effective}\n", url], timeout=15)
        if not saida.strip():
            continue
        final = None
        for linha in saida.splitlines():
            bl = linha.lower()
            if linha.startswith("URL_FINAL:"):
                final = linha.split(":", 1)[1].strip()
            if bl.startswith("server:"):
                achados.setdefault("servidor", linha.split(":", 1)[1].strip())
            if bl.startswith("www-authenticate:"):
                achados.setdefault("autenticacao", linha.split(":", 1)[1].strip())
                m = re.search(r'realm="([^"]+)"', linha)
                if m:
                    achados["modelo"] = m.group(1)
        if achados:
            # o endereço útil e aquele em que o roteador realmente respondeu,
            # depois de qualquer redirecionamento
            achados["url_admin"] = (final or url).rstrip("/")
            break
    return achados


def probe_devices(prefixo, timeout_total=14):
    """Varredura ARP da sub-rede. Dispara pings em paralelo e lê a tabela ARP."""
    if not prefixo:
        return {"erro": "sub-rede não detectada"}
    for i in range(1, 255):
        try:
            subprocess.Popen(["ping", "-c", "1", "-W", "300", "-t", "1",
                              "%s.%d" % (prefixo, i)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
    time.sleep(timeout_total)
    saida = sh(["arp", "-an"], timeout=15)
    disp = []
    for linha in saida.splitlines():
        if "incomplete" in linha or prefixo not in linha:
            continue
        m = re.search(r"\(([\d.]+)\)\s+at\s+([0-9a-f:]+)", linha, re.I)
        if m and not m.group(1).endswith(".255"):
            disp.append({"ip": m.group(1), "mac": m.group(2)})
    disp.sort(key=lambda d: int(d["ip"].split(".")[-1]))
    return {"quantidade": len(disp), "lista": disp}


def probe_latency(gateway, count=40):
    r = {"roteador": None, "internet": None}
    if gateway:
        r["roteador"] = medir_ping(gateway, count=count, intervalo=0.2)
    r["internet"] = medir_ping("1.1.1.1", count=max(20, count - 10), intervalo=0.2)
    return r


def probe_bufferbloat(gateway, segundos=14):
    """Latencia em repouso contra latencia com a rede saturada.
    Mede as duas coisas na mesma janela para nao confundir com hora do dia."""
    alvo = gateway or "1.1.1.1"
    repouso = medir_ping(alvo, count=40, intervalo=0.2)

    paradas = []
    resultados = []

    def puxar(url):
        resultados.append(baixar(url, segundos + 6))

    for _, _, url in SERVIDORES[:2]:
        for _ in range(3):
            t = threading.Thread(target=puxar, args=(url,), daemon=True)
            t.start()
            paradas.append(t)

    time.sleep(4)
    carga = medir_ping(alvo, count=40, intervalo=0.2)
    for t in paradas:
        t.join(timeout=segundos + 15)

    vazao = round(sum(resultados), 1) if resultados else None
    inc = None
    if repouso.get("media") and carga.get("media"):
        inc = round(carga["media"] - repouso["media"], 1)

    if inc is None:
        nota = "desconhecido"
    elif inc < 30:
        nota = "bom"
    elif inc < 100:
        nota = "moderado"
    else:
        nota = "ruim"

    return {"repouso": repouso, "sob_carga": carga, "aumento_ms": inc,
            "vazao_durante": vazao, "nota": nota,
            "saturou": bool(vazao and vazao > 1)}


def probe_throughput(segundos=12, completo=False):
    """Vazao por servidor, uma de cada vez, e depois um teste somado.
    Comparar servidores e o ponto: um deles pode ter rota ruim e mentir."""
    por_servidor = []
    for nome, onde, url in SERVIDORES:
        mbps = baixar(url, segundos)
        por_servidor.append({"servidor": nome, "local": onde, "mbps": mbps})
        time.sleep(1)

    validos = [s["mbps"] for s in por_servidor if s["mbps"] > 0]
    melhor = max(validos) if validos else 0.0
    suspeitos = [s["servidor"] for s in por_servidor
                 if melhor > 5 and s["mbps"] < melhor * 0.35]

    paralelo = None
    if completo and melhor > 0:
        res = []

        def puxar(url):
            res.append(baixar(url, segundos))

        ts = []
        for _, _, url in SERVIDORES[:2]:
            for _ in range(2):
                t = threading.Thread(target=puxar, args=(url,), daemon=True)
                t.start()
                ts.append(t)
        for t in ts:
            t.join(timeout=segundos + 15)
        paralelo = round(sum(res), 1) if res else None

    # Upload: medido depois do download para não disputarem a mesma banda.
    nome_up, onde_up, url_up = SERVIDOR_UPLOAD
    time.sleep(1)
    subida = enviar(url_up, max(6, segundos - 2))

    return {"por_servidor": por_servidor, "melhor_mbps": melhor,
            "rotas_suspeitas": suspeitos, "somado_4_fluxos": paralelo,
            "capacidade_estimada": max(melhor, paralelo or 0),
            "upload_mbps": subida, "upload_servidor": nome_up}


def _quantil(ordenados, fracao):
    """Quantil simples por posicao, sem dependencia externa."""
    if not ordenados:
        return None
    i = int(round(fracao * (len(ordenados) - 1)))
    return ordenados[max(0, min(len(ordenados) - 1, i))]


def _mediana(ordenados):
    if not ordenados:
        return None
    meio = len(ordenados) // 2
    if len(ordenados) % 2:
        return ordenados[meio]
    return (ordenados[meio - 1] + ordenados[meio]) / 2.0


PASSAGENS_DNS = 5


def probe_dns(dns_atual, passagens=PASSAGENS_DNS):
    """Compara o resolvedor em uso com resolvedores públicos.

    Mede em várias passagens INTERCALADAS e usa a MEDIANA, não a média.
    O motivo é concreto: numa rede com jitter alto, uma passagem única
    elege o vencedor por sorteio — ganha o resolvedor que calhou de ser
    medido fora do pico. Intercalar faz o pico atingir todos; a mediana
    descarta o pico em vez de espalhá-lo, como a média fazia.

    Além do tempo, devolve p25 e p75 de cada resolvedor. Quem lê decide
    se a diferença é real ou é só o espalhamento da própria rede: é isso
    que o campo 'separado' responde.
    """
    def consultou(servidor, dom):
        """Uma consulta: devolve os ms, ou None se nao respondeu.

        O Windows nao tem dig; tem nslookup, cuja saida vem traduzida.
        Em vez de procurar um rotulo em cada idioma, o teste e que o
        dominio perguntado aparece na resposta e que ela nao comeca com
        os tres asteriscos que o nslookup usa para erro em toda lingua.
        """
        t0 = time.time()
        if WINDOWS:
            saida = sh(["nslookup", "-timeout=3", dom, servidor], timeout=8)
            dt = (time.time() - t0) * 1000
            if dom.lower() in saida.lower() and "***" not in saida:
                return dt
            return None
        saida = sh(["dig", "+tries=1", "+time=3", "@" + servidor, dom, "A"],
                   timeout=8)
        dt = (time.time() - t0) * 1000
        if "ANSWER SECTION" in saida or "IN\tA" in saida:
            return dt
        return None

    def uma_passagem(servidor):
        tempos = []
        for dom in DOMINIOS_TESTE:
            ms = consultou(servidor, dom)
            if ms is not None:
                tempos.append(ms)
        return tempos

    atual = dns_atual[0] if dns_atual else None
    alvos = []
    if atual:
        alvos.append({"nome": "em uso (%s)" % atual, "ip": atual, "atual": True})
    for nome, ip in RESOLVEDORES:
        if ip == atual:
            continue
        alvos.append({"nome": nome, "ip": ip, "atual": False})

    amostras = dict((a["ip"], []) for a in alvos)
    for _ in range(max(1, passagens)):
        for a in alvos:          # intercalado: um pico atinge todos, nao um so
            amostras[a["ip"]].extend(uma_passagem(a["ip"]))

    linhas = []
    for a in alvos:
        v = sorted(amostras[a["ip"]])
        linha = dict(a)
        linha["amostras"] = len(v)
        if v:
            linha["ms"] = round(_mediana(v), 1)
            linha["ms_min"] = round(v[0], 1)
            linha["ms_max"] = round(v[-1], 1)
            linha["p25"] = round(_quantil(v, 0.25), 1)
            linha["p75"] = round(_quantil(v, 0.75), 1)
        else:
            linha["ms"] = None
        linhas.append(linha)

    validos = [l for l in linhas if l["ms"] is not None]
    melhor = min(validos, key=lambda l: l["ms"]) if validos else None
    atual_linha = next((l for l in linhas if l.get("atual")), None)
    ganho = None
    if melhor and atual_linha and atual_linha["ms"]:
        ganho = round(atual_linha["ms"] / melhor["ms"], 1) if melhor["ms"] else None

    # A diferenca so conta como real se as faixas nao se encostarem: o pior
    # quarto do melhor resolvedor ainda tem de ser melhor que o melhor quarto
    # do atual. Sem isso, trocar de DNS e trocar por ruido.
    separado = None
    if melhor and atual_linha and atual_linha.get("ms") is not None:
        if melhor is atual_linha:
            separado = False
        elif atual_linha.get("p25") is not None and melhor.get("p75") is not None:
            separado = atual_linha["p25"] > melhor["p75"]

    return {"linhas": linhas, "melhor": melhor["nome"] if melhor else None,
            "melhor_ip": melhor["ip"] if melhor else None,
            "ganho_possivel": ganho, "separado": separado,
            "passagens": max(1, passagens)}


def probe_mtu():
    """Descobre o MTU real do caminho por bisseccao."""
    def passa(payload):
        saida = sh(["ping", "-c", "1", "-D", "-s", str(payload), "-t", "3", "1.1.1.1"],
                   timeout=8)
        return "bytes from" in saida and "frag needed" not in saida

    if passa(1472):
        real = 1500
    else:
        lo, hi = 1200, 1472
        while lo < hi - 1:
            mid = (lo + hi) // 2
            if passa(mid):
                lo = mid
            else:
                hi = mid
        real = lo + 28

    cfg = None
    m = re.search(r"mtu (\d+)", sh(["ifconfig", "en0"], timeout=10))
    if m:
        cfg = int(m.group(1))
    return {"mtu_caminho": real, "mtu_configurado": cfg,
            "divergente": bool(cfg and real < cfg)}


def probe_ipv6():
    cfg = sh(["ifconfig"], timeout=10)
    globais = [l.split()[1] for l in cfg.splitlines()
               if "inet6" in l and "fe80" not in l and "::1" not in l]
    ok = False
    if globais:
        ok = "bytes from" in sh(["ping6", "-c", "2", "-i", "0.5",
                                 "2606:4700:4700::1111"], timeout=12)
    return {"enderecos": globais, "funciona": ok,
            "disponivel": bool(globais) and ok}


# --------------------------------------------------------------------------
# veredito
# --------------------------------------------------------------------------

def _com_snr(link):
    """Trecho ', com SNR de X dB' só quando existe SNR para citar."""
    snr = link.get("snr_medio")
    return (", com SNR de %s dB" % snr) if snr is not None else ""


def build_verdict(d):
    """Transforma as medições em achados ordenados por impacto."""
    ach = []

    def add(codigo, sev, titulo, texto, acao=None):
        ach.append({"codigo": codigo, "severidade": sev, "titulo": titulo,
                    "texto": texto, "acao": acao})

    link = d.get("link") or {}
    scan = d.get("scan") or {}
    lat = d.get("latencia") or {}
    bb = d.get("bufferbloat") or {}
    tp = d.get("vazao") or {}
    dns = d.get("dns") or {}
    rede = d.get("rede") or {}
    rot = d.get("roteador") or {}
    mtu = d.get("mtu") or {}
    ip6 = d.get("ipv6") or {}

    # --- canal congestionado ---
    banda = link.get("banda")
    meu_canal = link.get("canal")
    rec = scan.get("recomendacao_24") if banda == "2.4GHz" else scan.get("recomendacao_5")
    if rec and rec.get("melhor") and meu_canal and rec.get("tem_vizinhos"):
        atual = next((p for p in rec["detalhe"] if p["canal"] == meu_canal), None)
        melhor = next((p for p in rec["detalhe"] if p["canal"] == rec["melhor"]), None)
        if atual and melhor and atual.get("interferencia_dbm") is not None:
            if melhor.get("interferencia_dbm") is None:
                ganho = 99
            else:
                ganho = atual["interferencia_dbm"] - melhor["interferencia_dbm"]
            if ganho >= 6 and rec["melhor"] != meu_canal:
                # Canal ocupado só e problema se estiver realmente doendo.
                # Com SNR alto, latência estável e link rápido, o radio esta
                # dando conta e mandar o usuário mexer no roteador seria
                # alarme falso.
                # O limite de jitter aqui e o MESMO do achado de jitter mais
                # abaixo (25 ms). Com 20 ms o app chegou a marcar "canal
                # congestionado · alto impacto" numa rede de SNR 47,8 dB e link
                # de 433 Mbps — acusava dano que ele próprio não considerava
                # dano duas telas depois.
                saudavel, como = radio_saudavel(link, lat)
                quanto = ("bem" if ganho > 90 else "%s dB" % round(ganho, 1))
                if saudavel:
                    add("canal_ok", "baixa", "Canal ocupado, mas sem prejuízo medido",
                        "O canal %s tem vizinhos (interferência somada de %s dBm) e "
                        "o canal %s está %s mais limpo. Só que o seu link está bem: "
                        "%s e latência estável. Não há o que corrigir agora."
                        % (meu_canal, atual["interferencia_dbm"], rec["melhor"],
                           quanto, como),
                        "Guarde essa informação para o caso de a rede piorar.")
                else:
                    add("canal", "alta", "Canal congestionado",
                        "Você está no canal %s, onde a interferência dos vizinhos soma "
                        "%s dBm. O canal %s está %s mais limpo, e o seu link está "
                        "sofrendo com isso."
                        % (meu_canal, atual["interferencia_dbm"], rec["melhor"], quanto),
                        "Troque o canal para %s no painel do roteador%s."
                        % (rec["melhor"],
                           " em " + rot["url_admin"] if rot.get("url_admin") else ""))

    # --- vizinhos mais fortes que a própria rede ---
    meu = scan.get("meu_sinal")
    viz = scan.get("vizinhos") or []
    if meu is not None and viz:
        fortes = [v for v in viz if v["sinal"] > meu + 5 and v["banda"] == banda]
        snr_ok, _ = radio_saudavel(link, lat)
        if fortes and not snr_ok:
            add("vizinhos", "alta", "Vizinhos mais fortes que a sua rede",
                "%d rede(s) vizinha(s) chegam mais forte ao seu Mac do que a sua "
                "própria (a mais forte a %s dBm, contra os seus %s dBm). Seu "
                "aparelho perde a disputa por espaco no ar."
                % (len(fortes), fortes[0]["sinal"], meu),
                "Trocar de canal ajuda. Mudar para 5 GHz resolve, se o roteador tiver.")

    # --- sinal fraco ---
    if link.get("sinal_medio") is not None:
        v = link.get("veredito")
        if v == "ruim":
            add("sinal_ruim", "alta", "Sinal muito fraco",
                "Média de %s dBm%s. Nessa faixa, vídeo travando e "
                "quedas são esperados." % (link["sinal_medio"], _com_snr(link)),
                "Aproxime o roteador, tire-o de dentro de armário ou use repetidor.")
        elif v == "fraco":
            add("sinal_fraco", "media", "Sinal fraco",
                "Média de %s dBm%s. Funciona, mas vídeo em alta "
                "resolução começa a engasgar." % (link["sinal_medio"], _com_snr(link)),
                "Reposicionar o roteador deve render ganho perceptível.")

    # --- banda 2.4 sem 5GHz ---
    tem5 = any(v["banda"] == "5GHz" for v in viz)
    if banda == "2.4GHz":
        phy_sup = link.get("phy_suportado") or ""
        if "ac" in phy_sup or "ax" in phy_sup:
            add("banda_24", "media", "Você está em 2,4 GHz e seu Mac suporta mais",
                "Seu Mac anuncia suporte a %s, mas a conexão atual é %s em 2,4 GHz. "
                "A faixa de 2,4 GHz é a mais disputada e a mais lenta."
                % (phy_sup.strip(), link.get("phy")),
                "Se o roteador tiver rede 5 GHz, conecte-se a ela. Se não tiver, "
                "é o principal motivo para trocar de roteador."
                + ("" if tem5 else " Nenhuma rede 5 GHz foi vista por aqui."))

    # --- o primeiro salto e o trecho mais lento do caminho ---
    # Foi este o dado que fechou o caso do WR740N: 32 ms para atravessar a
    # própria sala contra 25 ms para chegar a Cloudflare. Nenhum achado
    # anterior olhava os dois números juntos, e separados eles não acusam nada.
    rr = lat.get("roteador") or {}
    ii = lat.get("internet") or {}
    gm, im = rr.get("media"), ii.get("media")
    if gm is not None and im is not None and im > 0:
        prop = gm / im
        if gm >= 15 and prop >= 0.9:
            add("gw_gargalo", "alta", "O seu roteador é o trecho mais lento do caminho",
                "Chegar ao seu próprio roteador leva %s ms. Chegar à internet, "
                "que fica muito mais longe, leva %s ms. O primeiro salto, de "
                "poucos metros, está custando %s do caminho inteiro. Um roteador "
                "saudavel responde em 1 a 5 ms."
                % (gm, im, "mais que tudo o que vem depois" if prop >= 1
                   else "quase tudo"),
                "Isso não é o seu provedor e dificilmente é interferência: é o "
                "aparelho não dando conta. Se o canal já estiver limpo e o sinal "
                "bom, é motivo para trocar o roteador.")
        elif gm >= 12 and prop >= 0.7:
            add("gw_pesa", "media", "O roteador pesa no caminho",
                "Ping de %s ms até o roteador contra %s ms até a internet. Ainda "
                "não é crítico, mas o primeiro salto já responde por boa parte do "
                "atraso total." % (gm, im),
                "Vale acompanhar. Se piorar, o próximo passo é trocar o aparelho.")

    # --- jitter alto ---
    r = lat.get("roteador") or {}
    if r.get("jitter") is not None and r.get("media") is not None:
        if r["jitter"] > 25 or (r.get("pico") or 0) > 200:
            add("jitter", "alta", "Latência instável até o roteador",
                "Ping ao roteador com média de %s ms, pico de %s ms e variação de "
                "%s ms. Para um aparelho dentro da sua casa, isso é muito: é o que "
                "faz chamada de vídeo travar e página pendurar."
                % (r["media"], r.get("pico"), r["jitter"]),
                "Quase sempre é interferência de rádio. Trocar de canal é o primeiro passo.")
    if r.get("perda") and r["perda"] > 1:
        add("perda", "alta", "Perda de pacote na rede local",
            "%.0f%% dos pacotes ao roteador não voltaram. Perda dentro de casa "
            "indica interferência severa ou problema de hardware." % r["perda"],
            "Verifique interferência, e teste por cabo para isolar o Wi-Fi.")

    # --- bufferbloat ---
    if bb.get("nota") == "ruim" and bb.get("saturou"):
        add("bufferbloat", "alta", "A rede engasga quando alguém baixa algo",
            "Com a conexão saturada, a latência subiu %s ms (de %s para %s ms de "
            "média). Na prática: quando alguém baixa um arquivo ou sobe vídeo, "
            "todo o resto fica lento."
            % (bb["aumento_ms"], (bb["repouso"] or {}).get("media"),
               (bb["sob_carga"] or {}).get("media")),
            "Chama-se bufferbloat. Resolve-se com roteador que tenha SQM "
            "(fq_codel ou CAKE); firmware de fábrica geralmente não tem.")
    elif bb.get("nota") == "moderado" and bb.get("saturou"):
        add("bufferbloat_medio", "media", "Latência sobe sob carga",
            "A latência aumentou %s ms com a rede saturada. Perceptível em jogo e "
            "chamada de vídeo, tolerável no resto." % bb["aumento_ms"],
            "Um roteador com SQM eliminaria isso.")

    # --- rota ruim para algum servidor ---
    if tp.get("rotas_suspeitas"):
        pior = ", ".join(tp["rotas_suspeitas"])
        add("rota_isp", "media", "Rota ruim da operadora para %s" % pior,
            "O mesmo link entregou %s Mbps no melhor servidor e muito menos em %s. "
            "Isso é problema de rota da operadora, não da sua casa, e nenhum "
            "roteador novo corrige." % (tp.get("melhor_mbps"), pior),
            "Vale reclamar com a operadora. Ao medir velocidade, nunca confie em "
            "um servidor só.")

    # --- upload baixo ---
    # Upload e o que derruba chamada de vídeo e trava envio de arquivo, e quase
    # sempre e muito menor que o download no plano residencial.
    up = tp.get("upload_mbps")
    baixada = tp.get("melhor_mbps") or 0
    if up is not None and up > 0:
        if up < 3:
            add("upload_baixo", "alta", "Upload muito baixo",
                "A subida mede %s Mbps. Abaixo de 3 Mbps a sua própria imagem "
                "trava em chamada de vídeo, envio de arquivo demora e até a "
                "navegacao sofre, porque todo pedido que você faz sobe por aqui."
                % up,
                "Confirme no contrato qual upload você paga. Se for maior que "
                "isso, é defeito e cabe reclamação.")
        elif up < 8:
            add("upload_apertado", "media", "Upload apertado",
                "A subida mede %s Mbps. Da para uma chamada de vídeo, mas não "
                "duas ao mesmo tempo, e qualquer envio grande vai competir com "
                "ela." % up,
                "Se você faz reunião por vídeo com frequência, é o número a "
                "melhorar no plano — mais do que a velocidade de download.")
        elif baixada > 0 and up < baixada / 15.0:
            add("assimetrica", "baixa", "Conexão bem assimetrica",
                "Desce %s Mbps e sobe %s Mbps, uma diferença de %dx. É o normal "
                "em plano residencial e não é defeito, mas explica por que enviar "
                "parece sempre mais lento que baixar."
                % (baixada, up, round(baixada / up)),
                "Nada a fazer, só saber. Se o upload te atrapalha no dia a dia, "
                "a solução é plano, não equipamento.")

    # --- DNS lento ---
    # So vira achado se a diferenca sobreviver ao espalhamento da rede.
    # Sem o 'separado', uma rede com jitter alto produz um vencedor
    # diferente em cada medicao, e o app passa a recomendar o sorteio.
    if dns.get("ganho_possivel") and dns["ganho_possivel"] >= 1.8:
        atual = next((l for l in dns["linhas"] if l.get("atual")), None)
        rapido = next((l for l in dns["linhas"]
                       if l["ip"] == dns.get("melhor_ip")), None)
        if dns.get("separado"):
            add("dns_lento", "media", "DNS lento",
                "Seu resolvedor atual leva %s ms (mediana de %d medidas); o %s "
                "leva %s ms, ou seja %sx mais rápido. A diferença é maior que a "
                "variação da própria rede, então é real. Isso atrasa o início de "
                "cada site."
                % ((atual or {}).get("ms"), (atual or {}).get("amostras") or 0,
                   dns.get("melhor"), (rapido or {}).get("ms"),
                   dns["ganho_possivel"]),
                "Troque o DNS para %s. No Mac: networksetup -setdnsservers Wi-Fi %s"
                % (dns.get("melhor_ip"), dns.get("melhor_ip")))
        else:
            add("dns_incerto", "baixa", "Medição de DNS sem conclusão",
                "Na mediana o %s saiu %sx mais rápido que o seu resolvedor "
                "atual, mas as faixas se cruzam: o atual variou de %s a %s ms "
                "e o outro de %s a %s ms. Num espalhamento desse tamanho o "
                "vencedor muda a cada medição — é sorteio, não diferença."
                % (dns.get("melhor"), dns["ganho_possivel"],
                   (atual or {}).get("ms_min"), (atual or {}).get("ms_max"),
                   (rapido or {}).get("ms_min"), (rapido or {}).get("ms_max")),
                "Não troque o DNS por causa disto: não há o que ganhar. O que "
                "espalha os tempos é a instabilidade do trecho até o roteador, "
                "e toda consulta de DNS passa por ali. Resolva o jitter e "
                "meça de novo.")

    if rede.get("dns_e_o_roteador"):
        add("dns_roteador", "baixa", "O DNS é o próprio roteador",
            "Seu Mac usa %s como DNS, que é o roteador. Roteadores domésticos "
            "costumam ter CPU fraca para isso." % rede.get("gateway"),
            "Um resolvedor público normalmente responde várias vezes mais rápido.")

    # --- roteador antigo ---
    modelo = rot.get("modelo") or ""
    if modelo:
        antigo = re.search(r"(WR\d{3}|WR\d{4}|Lite N|150Mbps|300Mbps)", modelo, re.I)
        if antigo:
            add("roteador_antigo", "alta", "Roteador de geração antiga",
                "O equipamento se identificou como \"%s\". Modelos dessa linha são "
                "802.11n, só 2,4 GHz, com portas de 100 Mbps e CPU fraca." % modelo,
                "Trocar por um dual-band Wi-Fi 5 ou 6 é a melhoria de maior impacto.")

    # --- MTU ---
    if mtu.get("divergente"):
        add("mtu", "baixa", "MTU do caminho menor que o configurado",
            "O caminho até a internet aceita no máximo %s bytes, mas sua interface "
            "está em %s. O sistema se adapta sozinho, ao custo de alguns "
            "milissegundos no início de cada conexão."
            % (mtu["mtu_caminho"], mtu["mtu_configurado"]),
            "Normalmente não vale mexer. Se quiser, o ajuste correto é no roteador.")

    # --- IPv6 ---
    if not ip6.get("disponivel"):
        add("ipv6", "baixa", "Sem IPv6",
            "Nenhum endereço IPv6 funcional. A maioria dos sites ainda funciona "
            "sem, mas alguns serviços ficam em rota pior.",
            "Depende da operadora habilitar, e do roteador suportar.")

    # --- nada encontrado ---
    if not ach:
        add("ok", "ok", "Nada de errado encontrado",
            "Sinal, latência, vazão, DNS e configuração estão todos dentro do "
            "esperado nesta medição.", None)

    ordem = {"alta": 0, "media": 1, "baixa": 2, "ok": 3}
    ach.sort(key=lambda a: ordem.get(a["severidade"], 9))

    # resumo em uma linha
    altas = sum(1 for a in ach if a["severidade"] == "alta")
    medias = sum(1 for a in ach if a["severidade"] == "media")
    if altas:
        resumo = "%d problema%s de alto impacto" % (altas, "s" if altas > 1 else "")
    elif medias:
        resumo = "%d ponto%s de atenção" % (medias, "s" if medias > 1 else "")
    else:
        resumo = "rede saudavel"

    return {"achados": ach, "resumo": resumo,
            "contagem": {"alta": altas, "media": medias,
                         "baixa": sum(1 for a in ach if a["severidade"] == "baixa")}}


# --------------------------------------------------------------------------
# camada de Windows
# --------------------------------------------------------------------------
# O motor, o veredito, o historico, o mapa e a interface sao os mesmos nos
# dois sistemas. So as sondas mudam, porque mudam os comandos. Tudo o que e
# especifico de Windows mora neste bloco.
#
# Tres decisoes que valem explicacao:
#
# 1. Onde da, os dados vem do PowerShell em JSON, nao de texto solto. Saida
#    de comando no Windows vem traduzida para o idioma do sistema: num
#    Windows em portugues o rotulo e "Gateway Padrao", no americano e
#    "Default Gateway". JSON do PowerShell tem nome de campo fixo em ingles
#    em qualquer idioma, entao o parser nao quebra ao atravessar a fronteira.
#
# 2. O que so existe em texto (netsh wlan) e lido por rotulo em varios
#    idiomas E por formato do valor, nunca por posicao da linha.
#
# 3. Windows nao expoe o piso de ruido, so a qualidade do sinal. Entao nao
#    ha SNR, e o veredito sabe disso: onde falta SNR ele decide pela forca do
#    sinal em vez de fingir que mediu.

WINDOWS = sys.platform.startswith("win")

# cp850/cp1252 sao o que o console do Windows costuma devolver; utf-8 primeiro
# porque o PowerShell moderno ja sai assim
CODECS = ("utf-8", "cp1252", "cp850", "latin-1")


def _decodificar(bruto):
    for c in CODECS:
        try:
            return bruto.decode(c)
        except (UnicodeDecodeError, LookupError):
            continue
    return bruto.decode("utf-8", "replace")


def powershell(script):
    """Roda PowerShell e devolve a saida como texto.

    Usa -EncodedCommand (base64 UTF-16LE) de proposito: o script tem aspas,
    cifroes e chaves, e passar isso por linha de comando do Windows e fonte
    conhecida de erro de citacao. Codificado, nao ha o que escapar."""
    if not WINDOWS:
        return ""
    import base64
    cab = "$ErrorActionPreference='SilentlyContinue';$ProgressPreference='SilentlyContinue';"
    b = base64.b64encode((cab + script).encode("utf-16-le")).decode("ascii")
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                            "-ExecutionPolicy", "Bypass", "-EncodedCommand", b],
                           capture_output=True, timeout=40,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return _decodificar(p.stdout or b"")
    except Exception:
        return ""


def ps_json(script):
    """PowerShell devolvendo JSON. Sempre embrulha em lista: ConvertTo-Json
    entrega objeto solto quando ha um item so e lista quando ha varios, e
    essa inconsistencia ja e armadilha classica."""
    txt = powershell(script).strip()
    if not txt:
        return []
    try:
        d = json.loads(txt)
    except Exception:
        return []
    return d if isinstance(d, list) else [d]


# ---- rotulos do netsh, por idioma -----------------------------------------
# netsh nao tem saida estruturada: so texto traduzido. Cada campo e procurado
# por um conjunto de rotulos possiveis, comparando sem acento e sem maiuscula.

def _simples(txt):
    """Minusculas e sem acento, para comparar rotulo traduzido."""
    try:
        import unicodedata
        txt = unicodedata.normalize("NFD", txt)
        txt = "".join(c for c in txt if unicodedata.category(c) != "Mn")
    except Exception:
        pass
    return txt.lower().strip()


ROTULOS = {
    "ssid":   ("ssid",),
    "bssid":  ("bssid",),
    "sinal":  ("signal", "sinal", "senal", "signalstarke"),
    "canal":  ("channel", "canal", "kanal"),
    "phy":    ("radio type", "tipo de radio", "tipo de radio", "funktyp"),
    "banda":  ("band", "banda", "frequenzband"),
    "rx":     ("receive rate", "taxa de recebimento", "velocidad de recepcion",
               "empfangsrate"),
    "tx":     ("transmit rate", "taxa de transmissao", "velocidad de transmision",
               "ubertragungsrate"),
    "estado": ("state", "estado", "status"),
    "nome":   ("name", "nome", "nombre"),
}


def _campo(rotulo_bruto):
    """Diz qual campo nosso um rotulo do netsh representa, ou None."""
    r = _simples(rotulo_bruto)
    # BSSID antes de SSID: "bssid" contem "ssid" e sem esta ordem cairia errado
    for chave in ("bssid", "ssid", "sinal", "canal", "phy", "banda", "rx", "tx",
                  "estado", "nome"):
        for alvo in ROTULOS[chave]:
            if r.startswith(alvo) or alvo in r:
                return chave
    return None


def _linhas_netsh(saida):
    """Quebra 'Rotulo : valor' preservando a ordem."""
    for linha in saida.splitlines():
        if ":" not in linha:
            continue
        rot, _, val = linha.partition(":")
        if not rot.strip():
            continue
        yield rot.strip(), val.strip()


def pct_para_dbm(pct):
    """Converte a 'qualidade' em porcentagem que o Windows reporta para dBm.

    A regra usada por todo mundo e dBm = pct/2 - 100, que mapeia 0-100% em
    -100 a -50 dBm. E aproximacao, nao medicao: o driver e que decide como
    calcula a porcentagem, e o valor nao tem a precisao do RSSI que o macOS
    entrega. Por isso o laudo marca o numero como aproximado."""
    try:
        p = max(0.0, min(100.0, float(pct)))
    except Exception:
        return None
    return round(p / 2.0 - 100.0, 1)


def _num(txt):
    m = re.search(r"-?\d+(?:[.,]\d+)?", txt or "")
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", "."))
    except Exception:
        return None


def _banda_normal(txt):
    """'5 GHz', '5GHz', '2,4 GHz' -> '5GHz' / '2.4GHz'."""
    if not txt:
        return None
    t = _simples(txt).replace(",", ".").replace(" ", "")
    if t.startswith("5"):
        return "5GHz"
    if t.startswith("2"):
        return "2.4GHz"
    if t.startswith("6"):
        return "6GHz"
    return None


def _sinal_do_valor(val):
    """O campo Sinal vem como '82%' na maioria dos adaptadores e como '-54 dBm'
    em alguns mais novos. Aceita os dois e diz qual era."""
    v = _simples(val)
    n = _num(val)
    if n is None:
        return None, None
    if "dbm" in v:
        return round(n, 1), "dbm"
    return pct_para_dbm(n), "pct"


# ---- sondas de radio ------------------------------------------------------

def _win_interface_bruta():
    return sh(["netsh", "wlan", "show", "interfaces"], timeout=20)


def win_link_uma_leitura():
    """Uma leitura do radio atual. Devolve dict parcial ou {}."""
    saida = _win_interface_bruta()
    if not saida.strip():
        return {}
    d = {}
    for rot, val in _linhas_netsh(saida):
        campo = _campo(rot)
        if campo is None or not val:
            continue
        if campo in d:          # ja preenchido: nao sobrescreve
            continue
        if campo == "sinal":
            sig, origem = _sinal_do_valor(val)
            d["sinal"] = sig
            d["sinal_origem"] = origem
        elif campo in ("canal", "rx", "tx"):
            d[campo] = _num(val)
        else:
            d[campo] = val
    if d.get("canal") is not None:
        c = int(d["canal"])
        d["banda_calc"] = "5GHz" if c > 14 else "2.4GHz"
    return d


def win_probe_link(amostras=4, pausa=1.0):
    """Mesma ideia da versao do Mac: varias amostras, porque uma leitura
    sozinha pode pegar o pior instante. Aqui nao ha ruido nem SNR — o Windows
    simplesmente nao expoe o piso de ruido — entao esses campos ficam None e
    o veredito trata a ausencia, em vez de inventar numero."""
    leituras, base = [], {}
    for n in range(amostras):
        u = win_link_uma_leitura()
        if not base and u:
            base = {
                "interface": u.get("nome"),
                "ssid": u.get("ssid"),
                "bssid": (u.get("bssid") or "").lower() or None,
                "phy": u.get("phy"),
                "canal": int(u["canal"]) if u.get("canal") is not None else None,
                # o netsh escreve "5 GHz" com espaço e traduzido; o resto
                # do app compara com "5GHz"/"2.4GHz", então vale o valor
                # derivado do número do canal, que não depende de idioma
                "banda": u.get("banda_calc") or _banda_normal(u.get("banda")),
                "largura": None,     # netsh nao informa largura de canal
                "seguranca": None,
                "conectado": bool(u.get("ssid")),
                # o netsh entrega o nome da rede sem pedir permissao nenhuma
                "ssid_visivel": bool(u.get("ssid")),
                "sinal_aproximado": u.get("sinal_origem") == "pct",
            }
        if u.get("sinal") is not None:
            leituras.append({"sinal": u["sinal"], "ruido": None, "snr": None,
                             "taxa": u.get("rx") or u.get("tx"), "mcs": None})
        if n < amostras - 1:
            time.sleep(pausa)

    if not leituras:
        base = base or {}
        base["erro"] = "sem leitura de sinal (Wi-Fi desconectado?)"
        base["amostras"] = []
        return base

    sinais = [l["sinal"] for l in leituras]
    taxas = [l["taxa"] for l in leituras if l["taxa"]]
    base.update({
        "amostras": leituras,
        "sinal_medio": round(sum(sinais) / len(sinais), 1),
        "sinal_min": min(sinais),
        "sinal_max": max(sinais),
        "snr_medio": None,
        "taxa_max": max(taxas) if taxas else None,
    })
    base["veredito"] = classificar_sinal(base["sinal_medio"])
    return base


def win_probe_scan():
    """Vizinhos por canal, de `netsh wlan show networks mode=bssid`.

    A saída é aninhada: cada SSID abre um bloco e dentro dele vêm um ou mais
    BSSID, cada um com sinal, canal e tipo de rádio. O parser acompanha esse
    aninhamento em vez de supor ordem fixa de linha. O formato de retorno é
    igual ao da versão do macOS, de propósito: assim o veredito e a interface
    não precisam saber em que sistema estão."""
    saida = sh(["netsh", "wlan", "show", "networks", "mode=bssid"], timeout=40)
    atual = win_link_uma_leitura()
    meu_canal = int(atual["canal"]) if atual.get("canal") is not None else None
    meu_sinal = atual.get("sinal")
    meu_bssid = (atual.get("bssid") or "").lower()

    vizinhos = []
    ssid_atual = None
    corrente = None

    def fechar():
        if not corrente:
            return
        if corrente.get("sinal") is None or not corrente.get("canal"):
            return
        # a propria rede nao e vizinha de si mesma
        if meu_bssid and corrente.get("bssid") == meu_bssid:
            return
        c = int(corrente["canal"])
        vizinhos.append({
            "canal": c,
            "banda": "5GHz" if c > 14 else "2.4GHz",
            "largura": None,          # netsh nao informa largura de canal
            "sinal": corrente["sinal"],
            "phy": corrente.get("phy"),
            "ssid": ssid_atual or "(oculta)",
        })

    for rot, val in _linhas_netsh(saida):
        campo = _campo(rot)
        if campo == "ssid":
            fechar(); corrente = None
            ssid_atual = val or "(oculta)"
        elif campo == "bssid":
            fechar()
            corrente = {"bssid": val.lower()}
        elif corrente is not None:
            if campo == "sinal":
                corrente["sinal"] = _sinal_do_valor(val)[0]
            elif campo == "canal":
                corrente["canal"] = _num(val)
            elif campo == "phy":
                corrente["phy"] = val
    fechar()

    por_canal = {}
    for v in vizinhos:
        c = v["canal"]
        if c not in por_canal:
            por_canal[c] = {"banda": v["banda"], "quantos": 0, "mais_forte": -120}
        por_canal[c]["quantos"] += 1
        if v["sinal"] > por_canal[c]["mais_forte"]:
            por_canal[c]["mais_forte"] = v["sinal"]

    return {
        "meu_canal": meu_canal,
        "meu_sinal": meu_sinal,
        "vizinhos": sorted(vizinhos, key=lambda x: -x["sinal"]),
        "por_canal": {str(k): v for k, v in sorted(por_canal.items())},
        "recomendacao_24": recomendar_canal(vizinhos, "2.4GHz"),
        "recomendacao_5": recomendar_canal(vizinhos, "5GHz"),
    }


# ---- rede -----------------------------------------------------------------

PS_REDE = """
$r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric |
     Select-Object -First 1
if (-not $r) { '{}'; exit }
$i  = $r.InterfaceIndex
$ad = Get-NetAdapter -InterfaceIndex $i
$ip = Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 |
      Select-Object -First 1
$ni = Get-NetIPInterface -InterfaceIndex $i -AddressFamily IPv4 |
      Select-Object -First 1
$dn = (Get-DnsClientServerAddress -InterfaceIndex $i -AddressFamily IPv4).ServerAddresses
$v6 = Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv6 -ErrorAction SilentlyContinue |
      Where-Object { $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1
[pscustomobject]@{
  gateway = $r.NextHop
  iface   = $ad.Name
  desc    = $ad.InterfaceDescription
  ip      = $ip.IPAddress
  prefixo = $ip.PrefixLength
  mtu     = $ni.NlMtu
  dns     = @($dn)
  ipv6    = $v6.IPAddress
} | ConvertTo-Json -Compress
"""


def win_probe_network():
    d = (ps_json(PS_REDE) or [{}])[0]
    gw = d.get("gateway") or None
    ip = d.get("ip") or None
    prefixo = d.get("prefixo")
    mascara = None
    pref_rede = None
    if ip and prefixo:
        try:
            bits = int(prefixo)
            v = (0xFFFFFFFF << (32 - bits)) & 0xFFFFFFFF
            mascara = ".".join(str((v >> s) & 0xFF) for s in (24, 16, 8, 0))
            if bits >= 24:
                pref_rede = ".".join(ip.split(".")[:3])
        except Exception:
            pass
    dns = [x for x in (d.get("dns") or []) if x]

    # primeiros saltos, para mostrar onde a casa termina e a operadora comeca
    saltos = []
    bruto = sh(["tracert", "-d", "-h", "5", "-w", "700", "1.1.1.1"], timeout=40)
    for linha in bruto.splitlines():
        m = re.match(r"\s*(\d+)\s+(.*)$", linha)
        if not m:
            continue
        n = int(m.group(1))
        resto = m.group(2)
        ipm = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", resto)
        msm = re.search(r"(\d+)\s*ms", resto)
        saltos.append({"n": n, "nome": ipm.group(1) if ipm else "*",
                       "ip": ipm.group(1) if ipm else None,
                       "ms": float(msm.group(1)) if msm else None})

    return {"interface": d.get("iface"), "descricao": d.get("desc"),
            "ip": ip, "gateway": gw, "mascara": mascara, "prefixo": pref_rede,
            "dns": dns, "mtu_interface": d.get("mtu"), "saltos": saltos,
            "ipv6_endereco": d.get("ipv6"),
            "dns_e_o_roteador": bool(gw and dns and dns[0] == gw)}


def win_probe_ipv6():
    d = (ps_json(PS_REDE) or [{}])[0]
    end = d.get("ipv6")
    globais = [end] if end else []
    ok = False
    if globais:
        ok = bool(RESPOSTA_MS.search(
            sh(["ping", "-6", "-n", "2", "-w", "1500",
                "2606:4700:4700::1111"], timeout=15)))
    return {"enderecos": globais, "funciona": ok,
            "disponivel": bool(globais) and ok}


def win_gateway_atual():
    d = (ps_json("(Get-NetRoute -DestinationPrefix '0.0.0.0/0' | "
                 "Sort-Object RouteMetric | Select-Object -First 1).NextHop | "
                 "ConvertTo-Json -Compress") or [None])[0]
    return d if isinstance(d, str) and d.count(".") == 3 else None


def win_bssid_atual():
    u = win_link_uma_leitura()
    b = (u.get("bssid") or "").lower()
    return b if re.match(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$", b) else None


# ---- ping -----------------------------------------------------------------
# O ping do Windows e mais pobre que o do Unix em dois pontos que importam
# aqui: nao aceita intervalo abaixo de um segundo (entao 20 pacotes levam 20
# segundos, e nao 4) e so reporta milissegundo inteiro. Por isso o numero de
# pacotes e menor nesta plataforma e a media vem de amostra mais grossa. Em
# vez de ler o resumo final, que vem traduzido, o parser soma as respostas uma
# a uma e calcula media, pico, jitter e perda aqui.

RESPOSTA_MS = re.compile(r"(?:time|tempo|tiempo|zeit|durata)\s*([<=])\s*(\d+)\s*ms",
                         re.IGNORECASE)


def win_parse_ping(saida, enviados):
    tempos = []
    for sinal, valor in RESPOSTA_MS.findall(saida):
        v = float(valor)
        # "<1ms" quer dizer "abaixo da resolucao do relogio", nao zero
        tempos.append(0.5 if sinal == "<" and v <= 1 else v)
    r = {"media": None, "pico": None, "min": None, "jitter": None, "perda": None}
    if enviados:
        r["perda"] = round(max(0.0, (enviados - len(tempos)) / enviados * 100.0), 1)
    if not tempos:
        return r
    m = sum(tempos) / len(tempos)
    var = sum((t - m) ** 2 for t in tempos) / len(tempos)
    r["media"] = round(m, 3)
    r["pico"] = round(max(tempos), 3)
    r["min"] = round(min(tempos), 3)
    r["jitter"] = round(var ** 0.5, 3)
    return r


def win_medir_ping(host, count=30, intervalo=0.2, timeout=None):
    # o intervalo e ignorado: o ping do Windows nao tem essa opcao
    n = max(4, min(count, 20))
    if timeout is None:
        timeout = n * 2 + 15
    saida = sh(["ping", "-n", str(n), "-w", "1500", host], timeout=timeout)
    r = win_parse_ping(saida, n)
    r["host"] = host
    r["pacotes"] = n
    return r


# ---- MTU ------------------------------------------------------------------

def win_probe_mtu():
    host = "1.1.1.1"
    """Busca binaria com o bit 'nao fragmentar'. No Windows o -l conta so os
    dados: o MTU e esse valor mais 28 bytes de cabecalho IP e ICMP."""
    def passa(carga):
        saida = sh(["ping", "-f", "-l", str(carga), "-n", "1", "-w", "1500", host],
                   timeout=15)
        return bool(RESPOSTA_MS.search(saida))

    cfg = (ps_json(PS_REDE) or [{}])[0].get("mtu")
    try:
        cfg = int(cfg) if cfg else None
    except Exception:
        cfg = None

    baixo, alto = 1200, 1472           # 1472 + 28 = 1500
    if passa(alto):
        real = 1500
    elif not passa(baixo):
        return {"mtu_caminho": None, "mtu_configurado": cfg, "divergente": False}
    else:
        while alto - baixo > 1:
            meio = (baixo + alto) // 2
            if passa(meio):
                baixo = meio
            else:
                alto = meio
        real = baixo + 28
    return {"mtu_caminho": real, "mtu_configurado": cfg,
            "divergente": bool(cfg and real < cfg)}


# ---- dispositivos na rede -------------------------------------------------

LINHA_ARP = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})")


def win_probe_devices(prefixo, timeout_total=25):
    """Acorda a sub-rede com pings curtos e le a tabela ARP. O formato de
    `arp -a` e traduzido, mas o par IP + MAC tem forma fixa, entao o parser
    procura o padrao em vez do rotulo."""
    if not prefixo:
        return {"erro": "sub-rede não detectada"}

    def tocar(ip):
        sh(["ping", "-n", "1", "-w", "300", ip], timeout=5)

    fila = ["%s.%d" % (prefixo, i) for i in range(1, 255)]
    threads = []
    for ip in fila:
        t = threading.Thread(target=tocar, args=(ip,), daemon=True)
        t.start()
        threads.append(t)
        while sum(1 for x in threads if x.is_alive()) > 60:
            time.sleep(0.05)
    fim = time.time() + timeout_total
    for t in threads:
        t.join(timeout=max(0.0, fim - time.time()))

    vistos = {}
    for ip, mac in LINHA_ARP.findall(sh(["arp", "-a"], timeout=20)):
        if not ip.startswith(prefixo + "."):
            continue
        if ip.endswith(".255"):
            continue
        vistos[ip] = mac.lower().replace("-", ":")
    disp = [{"ip": ip, "mac": mac} for ip, mac in sorted(
        vistos.items(), key=lambda kv: [int(x) for x in kv[0].split(".")])]
    return {"quantidade": len(disp), "lista": disp}


# ---- upload ---------------------------------------------------------------

def win_enviar(url, segundos):
    """No Windows nao existe /dev/zero, entao a subida vai de um arquivo
    temporario de zeros. O tamanho e escolhido alto o bastante para o
    --max-time cortar antes de acabar o arquivo mesmo em conexao rapida; se
    acabar antes, o numero ainda vale, so representa menos tempo medido."""
    import tempfile
    caminho = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
            caminho = f.name
            pedaco = b"\0" * (1024 * 1024)
            for _ in range(80):           # 80 MB: ~80 Mbps por 8 s de teste
                f.write(pedaco)
        # -T envia em fluxo; --data-binary @arquivo carregaria os 80 MB
        # inteiros na memoria antes de comecar a subir
        saida = sh(["curl", "-s", "-o", os.devnull, "-w", "%{speed_upload}",
                    "--max-time", str(segundos), "-X", "POST",
                    "-H", "Content-Type: application/octet-stream",
                    "-T", caminho, url],
                   timeout=segundos + 20)
        return round(float((saida or "0").strip()) * 8 / 1e6, 2)
    except Exception:
        return 0.0
    finally:
        if caminho:
            try:
                os.remove(caminho)
            except Exception:
                pass


# ---- troca das sondas pelas versoes de Windows ----------------------------
# As funcoes publicas continuam com o mesmo nome e a mesma assinatura, entao
# o veredito, o monitor, o mapa e a interface nao sabem em que sistema estao.

if WINDOWS:
    probe_link = win_probe_link
    probe_scan = win_probe_scan
    probe_network = win_probe_network
    probe_devices = win_probe_devices
    probe_mtu = win_probe_mtu
    probe_ipv6 = win_probe_ipv6
    medir_ping = win_medir_ping
    gateway_atual = win_gateway_atual
    bssid_atual = win_bssid_atual
    enviar = win_enviar


def autoteste():
    """Despeja a saida crua de cada comando que o app usa.

    Existe porque a parte de Windows foi escrita sem um Windows a mao: a
    saida desses comandos vem traduzida para o idioma do sistema e muda de
    versao para versao. Se algum numero do laudo sair errado ou vazio, rode
    `wifidoc.py --autoteste > saida.txt` e mande o arquivo: da para consertar
    o leitor sem adivinhacao. O arquivo nao contem senha; contem o nome da
    sua rede e os enderecos locais."""
    print("=" * 68)
    print("  AUTOTESTE  ·  %s  ·  versão %s" % (sys.platform, VERSION))
    print("  python %s" % sys.version.split()[0])
    print("=" * 68)

    if WINDOWS:
        comandos = [
            ("netsh wlan show interfaces",
             ["netsh", "wlan", "show", "interfaces"]),
            ("netsh wlan show networks mode=bssid",
             ["netsh", "wlan", "show", "networks", "mode=bssid"]),
            ("arp -a", ["arp", "-a"]),
            ("ping 1.1.1.1 (4)", ["ping", "-n", "4", "1.1.1.1"]),
            ("ping -f -l 1472", ["ping", "-f", "-l", "1472", "-n", "1", "1.1.1.1"]),
            ("curl --version", ["curl", "--version"]),
        ]
    else:
        comandos = [
            ("system_profiler SPAirPortDataType",
             ["system_profiler", "SPAirPortDataType"]),
            ("route -n get default", ["route", "-n", "get", "default"]),
            ("arp -an", ["arp", "-an"]),
            ("ping 1.1.1.1 (4)", ["ping", "-c", "4", "1.1.1.1"]),
            ("curl --version", ["curl", "--version"]),
        ]

    for titulo, cmd in comandos:
        print("\n" + "-" * 68)
        print("$ " + " ".join(cmd))
        print("-" * 68)
        saida = sh(cmd, timeout=45)
        print(saida.strip() or "(sem saída)")

    if WINDOWS:
        print("\n" + "-" * 68)
        print("$ powershell (consulta de rede em JSON)")
        print("-" * 68)
        print(powershell(PS_REDE).strip() or "(sem saída)")

    print("\n" + "-" * 68)
    print("O QUE O APP ENTENDEU DISSO")
    print("-" * 68)
    try:
        lk = probe_link(amostras=2, pausa=0.4)
        print("  link    : sinal %s dBm · SNR %s · canal %s %s · link %s Mbps"
              % (lk.get("sinal_medio"), lk.get("snr_medio"), lk.get("canal"),
                 lk.get("banda"), lk.get("taxa_max")))
        print("  rede    : %s" % lk.get("ssid"))
        if lk.get("sinal_aproximado"):
            print("            (sinal convertido de porcentagem: aproximado)")
    except Exception as e:
        print("  link    : FALHOU -> %s: %s" % (type(e).__name__, e))
    try:
        rd = probe_network()
        print("  gateway : %s · ip %s · dns %s"
              % (rd.get("gateway"), rd.get("ip"), ", ".join(rd.get("dns") or [])))
    except Exception as e:
        print("  rede    : FALHOU -> %s: %s" % (type(e).__name__, e))
    try:
        sc = probe_scan()
        print("  vizinhos: %d encontrados" % len(sc.get("vizinhos") or []))
    except Exception as e:
        print("  scan    : FALHOU -> %s: %s" % (type(e).__name__, e))
    try:
        gw = gateway_atual()
        pg = medir_ping(gw, count=6) if gw else {}
        print("  ping gw : média %s ms · jitter %s ms · perda %s%%"
              % (pg.get("media"), pg.get("jitter"), pg.get("perda")))
    except Exception as e:
        print("  ping    : FALHOU -> %s: %s" % (type(e).__name__, e))
    print()


# --------------------------------------------------------------------------
# mapa da casa
# --------------------------------------------------------------------------
# O diagnóstico completo mede de onde o Mac esta, e só. Para achar o cômodo
# ruim não adianta rodar o laudo inteiro em cada canto: são quatro minutos por
# ponto e a maior parte do que ele mede (DNS, MTU, rota da operadora) e igual
# na casa toda. O que muda de cômodo para cômodo e o radio. Então o mapa mede
# só o radio, em cerca de 9 segundos por ponto.

MAPA = {"pontos": [], "lock": threading.Lock(), "medindo": False}


def bssid_atual():
    """Qual antena esta te atendendo — em casa com repetidor e o que revela
    que o Mac grudou no aparelho distante.

    Vem de `ipconfig getsummary`, que responde em centesimos de segundo. Em
    macOS recente o sistema devolve literalmente "<redacted>" para processos
    sem permissao de Localizacao, e nesse caso a funcao devolve None em vez de
    gravar lixo: o regex so aceita endereco MAC de verdade."""
    for linha in sh(["ipconfig", "getsummary", "en0"], timeout=5).splitlines():
        m = re.search(r"BSSID\s*:\s*([0-9a-fA-F:]{11,17})", linha)
        if m:
            return m.group(1).lower()
    return None


def probe_ponto(nome, gw=None):
    """Mede um ponto da casa: so radio e latencia local, rapido o bastante
    para a pessoa estar andando com o notebook na mao.

    Cada leitura de sinal custa ~5,4 s porque `system_profiler` faz uma
    varredura completa do ar, e nao existe fonte de RSSI mais barata sem sudo.
    Por isso aqui sao 3 amostras sem pausa artificial (os 5,4 s ja separam uma
    da outra) e o ping corre em paralelo, em vez das 4 amostras com pausa de
    1 s do diagnostico — aquilo dava 27 s por comodo, tempo demais para quem
    esta de pe com o notebook na mao."""
    if gw is None:
        gw = gateway_atual()

    # Ping PRIMEIRO, e sozinho. A leitura de sinal faz uma varredura do ar que
    # atrapalha o próprio trafego: medindo os dois em paralelo o ping saiu em
    # 42 ms numa rede que responde em 11 ms. Sequencial custa 3 s a mais e não
    # mente.
    png = medir_ping(gw, count=15, intervalo=0.2) if gw else {}
    lk = probe_link(amostras=3, pausa=0.0)
    sinal = lk.get("sinal_medio")
    return {
        "nome": nome,
        "quando": time.strftime("%H:%M:%S"),
        "ssid": lk.get("ssid"),
        "bssid": bssid_atual(),
        "sinal": sinal,
        "sinal_min": lk.get("sinal_min"),
        "sinal_max": lk.get("sinal_max"),
        "snr": lk.get("snr_medio"),
        "taxa": lk.get("taxa_max"),
        "canal": lk.get("canal"),
        "banda": lk.get("banda"),
        "latencia": png.get("media"),
        "jitter": png.get("jitter"),
        "perda": png.get("perda"),
        "classe": classificar_sinal(sinal),
    }


# chave = valor interno comparado no codigo; texto = o que o usuario le
NOME_CLASSE = {"otimo": "ótimo", "bom": "bom", "fraco": "fraco",
               "ruim": "ruim", "desconhecido": "sem leitura"}


def veredito_mapa(pontos):
    """Transforma a lista de pontos em conclusao: onde esta ruim, o quanto, e
    o que fazer a respeito."""
    validos = [p for p in pontos if p.get("sinal") is not None]
    if not validos:
        return {"tem": False, "texto": "Nenhum ponto com leitura de sinal."}

    ordenados = sorted(validos, key=lambda p: p["sinal"], reverse=True)
    melhor, pior = ordenados[0], ordenados[-1]
    espalhamento = round(melhor["sinal"] - pior["sinal"], 1)
    fracos = [p for p in validos if p["classe"] in ("fraco", "ruim")]
    ruins = [p for p in validos if p["classe"] == "ruim"]

    # andar pela casa pode fazer o Mac pular de banda; isso e informação, não erro
    bandas = sorted(set(p.get("banda") for p in validos if p.get("banda")))
    redes = sorted(set(p.get("ssid") for p in validos if p.get("ssid")))

    notas = []
    if len(redes) > 1:
        notas.append("Você passou por mais de uma rede durante o mapeamento (%s). "
                     "Os pontos não são comparáveis entre si: refaça ficando numa "
                     "rede só." % ", ".join(redes))
    if len(bandas) > 1:
        notas.append("O Mac trocou de banda no meio do caminho (%s). Isso é normal "
                     "e costuma ser bom: ele pula para 2,4 GHz quando o 5 GHz fica "
                     "longe demais, porque 2,4 GHz atravessa parede melhor."
                     % " e ".join(bandas))

    if len(validos) == 1:
        # Um ponto não e um mapa. Dizer "cobertura boa em todos os pontos" com
        # uma medição só seria conclusao tirada de nada.
        u = validos[0]
        titulo = "Só um ponto medido"
        texto = ("%s marcou %s dBm (%s). Com um ponto só não dá para falar da "
                 "cobertura da casa: não existe com o que comparar."
                 % (u["nome"], u["sinal"], NOME_CLASSE.get(u["classe"], "?")))
        acao = ("Meça pelo menos mais dois cômodos, incluindo o pior lugar que "
                "você conhece. É a diferença entre eles que mostra onde está o "
                "problema.")
        nivel = "media"
    elif not fracos:
        titulo = "Cobertura boa em todos os pontos"
        texto = ("Os %d pontos medidos ficaram em nível bom ou melhor. "
                 "O pior deles, %s, marcou %s dBm, que ainda dá conta de vídeo "
                 "em alta resolução." % (len(validos), pior["nome"], pior["sinal"]))
        acao = ("Nada a fazer na cobertura. Se ainda sentir lentidão, o problema "
                "não é alcance do Wi-Fi: rode o diagnóstico completo.")
        nivel = "ok"
    else:
        nomes = ", ".join(p["nome"] for p in fracos)
        qualidade = "ruim" if ruins else "fraco"
        titulo = "%d ponto%s com sinal %s" % (len(fracos),
                                              "s" if len(fracos) > 1 else "",
                                              qualidade)
        texto = ("%s %s abaixo do aceitável. O melhor ponto da casa, %s, marcou "
                 "%s dBm; o pior, %s, marcou %s dBm — uma diferença de %s dB."
                 % (nomes,
                    "ficaram" if len(fracos) > 1 else "ficou",
                    melhor["nome"], melhor["sinal"], pior["nome"], pior["sinal"],
                    espalhamento))
        if espalhamento >= 25:
            acao = ("Diferença grande demais para resolver mudando canal. Ou o "
                    "roteador muda de lugar, para um ponto mais central e alto, "
                    "ou esses cômodos precisam de repetidor ou malha (mesh).")
        elif ruins:
            acao = ("Comece tirando o roteador de dentro de móvel, atrás de TV ou "
                    "no chão, e deixe-o alto e sem obstáculo. Se não resolver, "
                    "esses cômodos precisam de repetidor.")
        else:
            acao = ("Está na faixa em que reposicionar o roteador costuma bastar. "
                    "Tente antes de comprar repetidor.")
        nivel = "alta" if ruins else "media"

    # Com pontos de redes diferentes, qualquer veredito sobre "a cobertura da
    # casa" seria sobre duas casas ao mesmo tempo. Melhor não dar nenhum.
    if len(redes) > 1:
        titulo = "Mapeamento misturou %d redes" % len(redes)
        texto = ("Os pontos vieram de redes diferentes (%s), então não dá para "
                 "dizer onde a SUA cobertura está fraca: as barras abaixo estão "
                 "comparando coisas diferentes." % ", ".join(redes))
        acao = ("Apague os pontos da outra rede, ou refaça o mapeamento inteiro "
                "conectado numa rede só.")
        nivel = "media"

    return {"tem": True, "nivel": nivel, "titulo": titulo, "texto": texto,
            "acao": acao, "notas": notas,
            "melhor": melhor["nome"], "pior": pior["nome"],
            "espalhamento": espalhamento, "total": len(validos),
            "ordenados": ordenados}


def salvar_mapa(pontos):
    destino = os.path.join(SAIDA, "mapa-da-casa.csv")
    cols = ["nome", "quando", "ssid", "bssid", "sinal", "sinal_min", "sinal_max",
            "snr", "taxa", "canal", "banda", "latencia", "jitter", "perda",
            "classe"]
    try:
        with open(destino, "w") as f:
            f.write(",".join(cols) + "\n")
            for p in pontos:
                f.write(",".join(
                    str(p.get(c, "")).replace(",", " ") for c in cols) + "\n")
        return destino
    except Exception:
        return None


# --------------------------------------------------------------------------
# histórico e comparacao antes/depois
# --------------------------------------------------------------------------
# A coisa mais útil que da para fazer com este app não e uma medição: e duas.
# Você mede, mexe em alguma coisa (troca o canal, muda o roteador de lugar,
# liga no 5 GHz) e mede de novo. Sem guardar a anterior isso não existe.

# Quanto cada medida precisa variar para não ser só ruído de medição.
# Abaixo disso o app diz "igual" em vez de inventar uma melhora.
RUIDO = {
    "sinal":   {"abs": 3.0},
    "snr":     {"abs": 3.0},
    "taxa":    {"pct": 0.10},
    "gw":      {"pct": 0.20, "abs": 2.0},
    "jitter":  {"pct": 0.20, "abs": 2.0},
    "pico":    {"pct": 0.25, "abs": 10.0},
    "net":     {"pct": 0.20, "abs": 2.0},
    "down":    {"pct": 0.15},
    "up":      {"pct": 0.15},
}


_DADOS = {"pasta": None}


def dados():
    if _DADOS["pasta"] is None:
        _DADOS["pasta"] = pasta_dados()
    return _DADOS["pasta"]


def pasta_historico():
    d = os.path.join(dados(), "historico")
    try:
        if not os.path.isdir(d):
            os.makedirs(d)
        os.listdir(d)
    except Exception:
        return None
    return d


def _resumo_para_historico(d):
    """So o que a comparacao precisa. Guardar o laudo inteiro multiplicado por
    dezenas de execucoes nao serve para nada e enche a pasta do usuario."""
    link = d.get("link") or {}
    lat = d.get("latencia") or {}
    r = lat.get("roteador") or {}
    i = lat.get("internet") or {}
    tp = d.get("vazao") or {}
    rot = d.get("roteador") or {}
    return {
        "quando": d.get("quando"),
        "ssid": link.get("ssid"),
        "canal": link.get("canal"),
        "banda": link.get("banda"),
        "largura": link.get("largura"),
        "modelo_roteador": rot.get("modelo"),
        "completo": bool((d.get("bufferbloat") or {})),
        "sinal": link.get("sinal_medio"),
        "snr": link.get("snr_medio"),
        "taxa": link.get("taxa_max"),
        "gw": r.get("media"),
        "jitter": r.get("jitter"),
        "pico": r.get("pico"),
        "perda_gw": r.get("perda"),
        "net": i.get("media"),
        "down": tp.get("melhor_mbps"),
        "up": tp.get("upload_mbps"),
        "resumo": (d.get("veredito") or {}).get("resumo"),
    }


def salvar_historico(d):
    pasta = pasta_historico()
    if not pasta:
        return None
    nome = "laudo-%s.json" % time.strftime("%Y%m%d-%H%M%S")
    caminho = os.path.join(pasta, nome)
    try:
        with open(caminho, "w") as f:
            json.dump(_resumo_para_historico(d), f,
                      indent=2, ensure_ascii=False, default=str)
    except Exception:
        return None
    # poda: mantem as 60 mais recentes
    try:
        arqs = sorted(a for a in os.listdir(pasta)
                      if a.startswith("laudo-") and a.endswith(".json"))
        for velho_arq in arqs[:-60]:
            os.remove(os.path.join(pasta, velho_arq))
    except Exception:
        pass
    return caminho


# Por que o erro de leitura nao pode ser engolido:
#
# Este except devolvia [] em silencio. Com a pasta em ~/Documents o macOS
# recusava listar, o historico parecia vazio e toda medicao anunciava
# "primeira medicao nesta rede" - uma afirmacao falsa, com cara de normal,
# bem no recurso que existe para comparar antes e depois. Ninguem desconfia
# de um app que diz "nao ha nada anterior"; qualquer um desconfia de um que
# diz "nao consegui ler".
ERRO_HISTORICO = {"msg": None}


def ler_historico():
    ERRO_HISTORICO["msg"] = None
    pasta = pasta_historico()
    if not pasta:
        ERRO_HISTORICO["msg"] = "não consegui abrir a pasta do histórico"
        return []
    saida = []
    try:
        arqs = sorted(a for a in os.listdir(pasta)
                      if a.startswith("laudo-") and a.endswith(".json"))
    except Exception as e:
        ERRO_HISTORICO["msg"] = ("o sistema não deixou ler a pasta %s (%s)"
                                 % (pasta, type(e).__name__))
        return []
    ruins = 0
    for a in arqs:
        try:
            with open(os.path.join(pasta, a), encoding="utf-8") as f:
                saida.append(json.load(f))
        except Exception:
            ruins += 1
    if ruins and not saida:
        ERRO_HISTORICO["msg"] = ("os %d arquivos do histórico não puderam ser "
                                 "lidos" % ruins)
    return saida


def _mudou(chave, agora, antes):
    """Devolve -1 (caiu), 0 (igual dentro do ruído) ou 1 (subiu)."""
    if agora is None or antes is None:
        return None
    delta = agora - antes
    lim = RUIDO.get(chave) or {}
    minimo = lim.get("abs", 0.0)
    if "pct" in lim and antes:
        minimo = max(minimo, abs(antes) * lim["pct"])
    if abs(delta) < minimo:
        return 0
    return 1 if delta > 0 else -1


# Para cada medida: rotulo, unidade e se subir e bom.
MEDIDAS = [
    ("sinal",  "Sinal",                 " dBm",  True),
    ("snr",    "Relação sinal/ruído",   " dB",   True),
    ("taxa",   "Taxa de link",          " Mbps", True),
    ("gw",     "Latência ao roteador",  " ms",   False),
    ("jitter", "Jitter ao roteador",    " ms",   False),
    ("pico",   "Pico ao roteador",      " ms",   False),
    ("net",    "Latência à internet",   " ms",   False),
    ("down",   "Download",              " Mbps", True),
    ("up",     "Upload",                " Mbps", True),
]


def comparar_com_anterior(d):
    """Compara esta execucao com a anterior NA MESMA REDE. Comparar com a
    medicao de outra rede produziria uma tabela bonita e sem sentido."""
    atual = _resumo_para_historico(d)
    ssid = atual.get("ssid")
    anteriores = [h for h in ler_historico()
                  if h.get("ssid") and h.get("ssid") == ssid]
    if not anteriores:
        if ERRO_HISTORICO["msg"]:
            # nunca dizer "primeira medicao" quando a verdade e "nao consegui ler"
            return {"tem": False, "motivo": "falha",
                    "texto": "não consegui ler o histórico: %s"
                             % ERRO_HISTORICO["msg"]}
        return {"tem": False,
                "motivo": "primeira" if ssid else "sem_rede",
                "texto": ("primeira medição nesta rede" if ssid
                          else "rede não identificada")}
    antes = anteriores[-1]

    linhas = []
    melhoraram = piorara = 0
    for chave, rotulo, unidade, subir_e_bom in MEDIDAS:
        a, b = atual.get(chave), antes.get(chave)
        if a is None or b is None:
            continue
        dirr = _mudou(chave, a, b)
        if dirr is None:
            continue
        if dirr == 0:
            estado = "igual"
        else:
            bom = (dirr > 0) == subir_e_bom
            estado = "melhorou" if bom else "piorou"
            if bom:
                melhoraram += 1
            else:
                piorara += 1
        # Percentual sobre dBm não quer dizer nada: dBm e escala logaritmica e
        # negativa, "11% melhor" num sinal e frase sem sentido. Nesses dois a
        # diferença em dB já e a medida certa.
        var = None
        if b and chave not in ("sinal", "snr"):
            var = round((a - b) / abs(b) * 100.0, 1)
        linhas.append({"chave": chave, "rotulo": rotulo, "unidade": unidade,
                       "antes": b, "agora": a, "delta": round(a - b, 2),
                       "variacao_pct": var, "estado": estado})

    # o que mudou no ambiente entre as duas medições
    mudancas = []
    if antes.get("canal") != atual.get("canal"):
        mudancas.append("canal %s -> %s" % (antes.get("canal"), atual.get("canal")))
    if antes.get("banda") != atual.get("banda"):
        mudancas.append("banda %s -> %s" % (antes.get("banda"), atual.get("banda")))
    if antes.get("largura") != atual.get("largura"):
        mudancas.append("largura %s -> %s MHz" % (antes.get("largura"),
                                                  atual.get("largura")))
    if (antes.get("modelo_roteador") and atual.get("modelo_roteador")
            and antes["modelo_roteador"] != atual["modelo_roteador"]):
        mudancas.append("roteador %s -> %s" % (antes["modelo_roteador"],
                                               atual["modelo_roteador"]))

    if melhoraram and not piorara:
        veredito = "melhorou"
    elif piorara and not melhoraram:
        veredito = "piorou"
    elif melhoraram or piorara:
        veredito = "misto"
    else:
        veredito = "igual"

    return {"tem": True, "quando_antes": antes.get("quando"),
            "ssid": ssid, "linhas": linhas, "mudancas": mudancas,
            "veredito": veredito,
            "melhoraram": melhoraram, "pioraram": piorara,
            "total_na_rede": len(anteriores) + 1}


# --------------------------------------------------------------------------
# execucao
# --------------------------------------------------------------------------
class Execucao(object):
    def __init__(self, completo=False):
        self.completo = completo
        self.inicio = time.time()
        self.passo = 0
        self.total = 11 if completo else 8
        self.rotulo = "iniciando"
        self.dados = {}
        self.pronto = False
        self.erro = None
        self.lock = threading.Lock()

    def marca(self, rotulo):
        with self.lock:
            self.passo += 1
            self.rotulo = rotulo

    def estado(self):
        with self.lock:
            return {
                "passo": self.passo, "total": self.total, "rotulo": self.rotulo,
                "pronto": self.pronto, "erro": self.erro,
                "segundos": round(time.time() - self.inicio, 1),
                "completo": self.completo,
                "dados": self.dados,
            }


def executar(ex):
    try:
        d = ex.dados

        ex.marca("lendo a interface e a rede")
        d["rede"] = probe_network()
        gw = d["rede"].get("gateway")
        pref = d["rede"].get("prefixo")

        ex.marca("medindo o sinal (várias amostras)")
        d["link"] = probe_link(amostras=6 if ex.completo else 4)

        ex.marca("varrendo os canais vizinhos")
        d["scan"] = probe_scan()

        ex.marca("identificando o roteador")
        d["roteador"] = probe_router(gw)

        ex.marca("medindo latência e perda")
        d["latencia"] = probe_latency(gw, count=40 if ex.completo else 25)

        ex.marca("comparando resolvedores de DNS")
        d["dns"] = probe_dns(d["rede"].get("dns") or [])

        ex.marca("medindo velocidade em vários servidores")
        d["vazao"] = probe_throughput(segundos=14 if ex.completo else 9,
                                      completo=ex.completo)

        if ex.completo:
            ex.marca("testando latência sob carga (bufferbloat)")
            d["bufferbloat"] = probe_bufferbloat(gw)

            ex.marca("descobrindo o MTU do caminho")
            d["mtu"] = probe_mtu()

            ex.marca("verificando IPv6")
            d["ipv6"] = probe_ipv6()

            ex.marca("procurando dispositivos na rede")
            d["dispositivos"] = probe_devices(pref)
        else:
            ex.marca("verificando IPv6")
            d["ipv6"] = probe_ipv6()

        d["veredito"] = build_verdict(d)
        d["versao"] = VERSION
        d["quando"] = time.strftime("%Y-%m-%d %H:%M:%S")
        d["correcoes"] = correcoes(d)
        # comparar ANTES de salvar, senao esta execucao vira a própria anterior
        d["comparacao"] = comparar_com_anterior(d)
        salvar_historico(d)
    except Exception as e:
        ex.erro = "%s: %s" % (type(e).__name__, e)
    finally:
        with ex.lock:
            ex.pronto = True
            ex.rotulo = "concluido"
            ex.passo = ex.total


# --------------------------------------------------------------------------
# monitor de longa duração
# --------------------------------------------------------------------------

def gateway_atual():
    """Gateway de agora, nao o da partida: num monitor longo a maquina pode
    trocar de rede no meio, e insistir no gateway antigo registra 100% de
    perda que nao existe."""
    m = re.search(r"gateway:\s*([\d.]+)", sh(["route", "-n", "get", "default"], timeout=10))
    return m.group(1) if m else None


def monitorar(intervalo, minutos, destino):
    fim = time.time() + minutos * 60
    cab = ("ts,hora,rede,gateway,sinal_dbm,ruido_dbm,snr_db,taxa_mbps,canal,"
           "gw_media_ms,gw_pico_ms,gw_jitter_ms,gw_perda,"
           "net_media_ms,net_pico_ms,net_perda,melhor_mbps\n")
    novo = not os.path.exists(destino)
    with open(destino, "a") as f:
        if novo:
            f.write(cab)
        n = 0
        while time.time() < fim:
            n += 1
            lk = probe_link(amostras=2, pausa=0.5)
            gw = gateway_atual()
            g = medir_ping(gw, count=20, intervalo=0.2) if gw else {}
            i = medir_ping("1.1.1.1", count=20, intervalo=0.2)
            mb = ""
            if n % 10 == 1:
                mb = probe_throughput(segundos=10).get("melhor_mbps", "")
            f.write("%d,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n" % (
                int(time.time()), time.strftime("%H:%M"),
                (lk.get("ssid") or "").replace(",", " "), gw or "",
                lk.get("sinal_medio", ""), (lk.get("amostras") or [{}])[0].get("ruido", ""),
                lk.get("snr_medio", ""), lk.get("taxa_max", ""), lk.get("canal", ""),
                g.get("media", ""), g.get("pico", ""), g.get("jitter", ""), g.get("perda", ""),
                i.get("media", ""), i.get("pico", ""), i.get("perda", ""), mb))
            f.flush()
            sys.stdout.write("\r  amostra %d gravada às %s   " % (n, time.strftime("%H:%M:%S")))
            sys.stdout.flush()
            time.sleep(max(5, intervalo))
    print("\n  monitor concluído: %s" % destino)


# --------------------------------------------------------------------------
# saída no terminal
# --------------------------------------------------------------------------

C = {"r": "\033[0m", "b": "\033[1m", "dim": "\033[2m",
     "verde": "\033[32m", "amar": "\033[33m", "verm": "\033[31m", "azul": "\033[36m"}


def imprimir_cli(d):
    sev_cor = {"alta": C["verm"], "media": C["amar"], "baixa": C["azul"], "ok": C["verde"]}
    sev_nome = {"alta": "ALTO IMPACTO", "media": "ATENÇÃO", "baixa": "MENOR", "ok": "OK"}
    v = d.get("veredito") or {}
    link = d.get("link") or {}
    rede = d.get("rede") or {}

    print("\n" + "=" * 68)
    print("  %sDIAGNÓSTICO WI-FI%s  ·  %s" % (C["b"], C["r"], d.get("quando", "")))
    print("=" * 68)
    print("  canal %s em %s, %s, largura %s MHz" % (
        link.get("canal"), link.get("banda"), link.get("phy"), link.get("largura")))
    snr_txt = ("SNR %s dB" % link["snr_medio"]) if link.get("snr_medio") is not None \
        else "SNR indisponível"
    print("  sinal %s dBm (de %s a %s)%s · %s · link até %s Mbps" % (
        link.get("sinal_medio"), link.get("sinal_min"), link.get("sinal_max"),
        " [aproximado]" if link.get("sinal_aproximado") else "",
        snr_txt, link.get("taxa_max")))
    print("  gateway %s · ip %s · dns %s" % (
        rede.get("gateway"), rede.get("ip"), ", ".join(rede.get("dns") or [])))
    rot = d.get("roteador") or {}
    if rot.get("modelo"):
        print("  roteador: %s" % rot["modelo"])

    lat = (d.get("latencia") or {}).get("roteador") or {}
    print("\n  %sLATÊNCIA AO ROTEADOR%s  média %s ms · pico %s ms · jitter %s ms · perda %s%%"
          % (C["dim"], C["r"], lat.get("media"), lat.get("pico"),
             lat.get("jitter"), lat.get("perda")))

    tp = d.get("vazao") or {}
    print("  %sVELOCIDADE%s" % (C["dim"], C["r"]))
    for s in tp.get("por_servidor") or []:
        print("      %-12s %8s Mbps" % (s["servidor"], s["mbps"]))
    if tp.get("somado_4_fluxos"):
        print("      %-12s %8s Mbps" % ("4 fluxos", tp["somado_4_fluxos"]))
    if tp.get("upload_mbps"):
        print("      %-12s %8s Mbps  (subida, servidor único)"
              % ("upload", tp["upload_mbps"]))

    bb = d.get("bufferbloat") or {}
    if bb.get("aumento_ms") is not None:
        print("  %sSOB CARGA%s  latência +%s ms (nota: %s)"
              % (C["dim"], C["r"], bb["aumento_ms"], bb["nota"]))

    cmp_ = d.get("comparacao") or {}
    if cmp_.get("tem"):
        print("\n  %sCOMPARADO COM %s%s  (%s)"
              % (C["dim"], cmp_.get("quando_antes"), C["r"], cmp_.get("veredito")))
        if cmp_.get("mudancas"):
            print("      mudou: %s" % " / ".join(cmp_["mudancas"]))
        cores = {"melhorou": C["verde"], "piorou": C["verm"], "igual": C["dim"]}
        setas = {"melhorou": "^", "piorou": "v", "igual": "="}
        for l in cmp_.get("linhas") or []:
            cor = cores.get(l["estado"], "")
            print("      %s%s %-22s %8s%s -> %s%s%s"
                  % (cor, setas.get(l["estado"], "?"), l["rotulo"],
                     l["antes"], l["unidade"], l["agora"], l["unidade"], C["r"]))
    elif cmp_.get("motivo"):
        print("\n  %s(%s - rode de novo depois de mexer em algo para comparar)%s"
              % (C["dim"], cmp_.get("texto") or cmp_["motivo"], C["r"]))

    print("\n" + "-" * 68)
    print("  %s%s%s" % (C["b"], (v.get("resumo") or "").upper(), C["r"]))
    print("-" * 68)
    for a in v.get("achados") or []:
        cor = sev_cor.get(a["severidade"], "")
        print("\n  %s[%s]%s %s%s%s" % (cor, sev_nome.get(a["severidade"], "?"), C["r"],
                                       C["b"], a["titulo"], C["r"]))
        for linha in quebrar(a["texto"], 64):
            print("      " + linha)
        if a.get("acao"):
            print("      %s-> %s%s" % (C["azul"], a["acao"], C["r"]))
    print()


def quebrar(texto, largura):
    palavras = (texto or "").split()
    linhas, atual = [], ""
    for p in palavras:
        if len(atual) + len(p) + 1 > largura:
            linhas.append(atual)
            atual = p
        else:
            atual = (atual + " " + p).strip()
    if atual:
        linhas.append(atual)
    return linhas


# --------------------------------------------------------------------------
# correcoes
# --------------------------------------------------------------------------
# O app corrige o que esta do lado desta maquina, e nao corrige o que esta
# dentro do roteador. A fronteira nao e tecnica: mexer no roteador exige a
# senha do painel, e este app nunca pede senha nenhuma, de ninguem.
#
# Dai os quatro tipos de acao:
#
#   "app"      o app executa agora, sem senha, e da para desfazer. Sao
#              poucas e estao todas em ACOES_EXEC. A lista e fechada de
#              proposito: quem dispara a acao e uma pagina de navegador, e
#              pagina de navegador nao manda comando, manda no maximo o
#              nome de uma acao que ja existe aqui dentro.
#   "abrir"    o app abre uma pagina ou um painel de ajustes do sistema.
#              Nao altera nada por conta propria.
#   "comando"  precisa de administrador. O app monta a linha exata e explica
#              o que ela faz; quem cola no terminal e digita a senha e voce.
#   "voce"     e dentro do roteador ou e fisico. O app da o passo a passo
#              com os valores certos e depois mede de novo para dizer se
#              funcionou.
#
# Toda acao do tipo "app" carrega como desfazer, e nenhuma delas toca em
# senha, em conta ou em nada fora da configuracao de rede desta maquina.

# Os dois enderecos IPv4 de cada servico E os dois IPv6.
#
# O IPv6 entra de proposito: esta maquina ja tinha um resolvedor IPv6
# configurado, e uma troca so com IPv4 derrubaria esse lado sem avisar. Numa
# rede sem IPv6 os enderecos extras nao atrapalham - o sistema simplesmente
# nao os usa.
# O laudo e a interface sao os mesmos nos dois sistemas, entao o texto nao
# pode dizer "Mac" para quem esta no Windows.
CMD_RADIO = ('netsh interface set interface name="%s" admin=disable\n'
             'netsh interface set interface name="%s" admin=enable')
CMD_MTU = 'netsh interface ipv4 set subinterface "%s" mtu=%s store=persistent'
CMD_DNS_VOLTAR = 'netsh interface ip set dns name="%s" dhcp'

DESTA_MAQUINA = "deste PC" if WINDOWS else "deste Mac"
O_SISTEMA = "o Windows" if WINDOWS else "o macOS"

PARES_DNS = {
    "1.1.1.1": ["1.1.1.1", "1.0.0.1",
                "2606:4700:4700::1111", "2606:4700:4700::1001"],
    "8.8.8.8": ["8.8.8.8", "8.8.4.4",
                "2001:4860:4860::8888", "2001:4860:4860::8844"],
    "9.9.9.9": ["9.9.9.9", "149.112.112.112",
                "2620:fe::fe", "2620:fe::9"],
}

AJUSTES_REDE = "x-apple.systempreferences:com.apple.Network-Settings.extension"
AJUSTES_LOCAL = ("x-apple.systempreferences:com.apple.preference.security"
                 "?Privacy_LocationServices")


# Desfazer precisa devolver o que estava, nao o padrao de fabrica.
#
# O DNS desta maquina pode ter sido configurado a mao - foi o caso aqui: o
# 1.1.1.1 entrou por recomendacao do diagnostico anterior. Um botao de
# desfazer que simplesmente esvaziasse o campo apagaria essa escolha e
# devolveria o DNS do roteador, que e justamente o que se queria evitar.
# Entao antes de mudar qualquer coisa o app anota o valor antigo em disco, e
# desfazer restaura exatamente aquilo.

def _arquivo_estado():
    return os.path.join(dados(), "estado-correcoes.json")


def _ler_estado():
    try:
        with open(_arquivo_estado(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _gravar_estado(chave, valor):
    e = _ler_estado()
    e[chave] = valor
    try:
        with open(_arquivo_estado(), "w", encoding="utf-8") as f:
            json.dump(e, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def juntar(itens):
    """'a, b e c' em vez de 'a e b e c'."""
    itens = [str(i) for i in itens if i]
    if len(itens) <= 1:
        return itens[0] if itens else ""
    return ", ".join(itens[:-1]) + " e " + itens[-1]


def dns_atual(svc):
    """Os DNS configurados agora. Lista vazia significa 'nenhum', isto e, o
    que o roteador entregar via DHCP."""
    saida = sh(["networksetup", "-getdnsservers", svc], timeout=12)
    return [l.strip() for l in saida.splitlines()
            if re.match(r"^[0-9a-fA-F:.]+$", l.strip())]


def rodar(cmd, timeout=30):
    """Como sh(), mas devolve (codigo, saida, erro). As correcoes precisam
    saber se deu certo; as sondas nao precisavam."""
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           if WINDOWS else 0)
        dec = (lambda b: _decodificar(b or b"")) if WINDOWS \
            else (lambda b: (b or b"").decode("utf-8", "replace"))
        return p.returncode, dec(p.stdout).strip(), dec(p.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "", "o comando passou do tempo"
    except Exception as e:
        return 1, "", str(e)


def _iface_padrao():
    if WINDOWS:
        return None
    m = re.search(r"interface:\s*(\w+)",
                  sh(["route", "-n", "get", "default"], timeout=10))
    return m.group(1) if m else "en0"


def servico_wifi():
    """Nome do servico de rede que o networksetup entende. Quase sempre
    'Wi-Fi', mas o usuario pode ter renomeado, e ai o comando com o nome
    chutado falha silenciosamente."""
    if WINDOWS:
        return "Wi-Fi"
    iface = _iface_padrao()
    saida = sh(["networksetup", "-listallhardwareports"], timeout=15)
    for bloco in saida.split("Hardware Port:")[1:]:
        linhas = [l.strip() for l in bloco.strip().splitlines()]
        if not linhas:
            continue
        nome = linhas[0]
        for l in linhas[1:]:
            if l.startswith("Device:") and l.split(":", 1)[1].strip() == iface:
                return nome
    return "Wi-Fi"


def redes_conhecidas():
    """As redes que esta maquina ja sabe acessar, sem senha nenhuma a
    digitar: a chave ja esta no chaveiro do sistema.

    Nao da para saber daqui quais estao ao alcance agora, nem em que faixa
    cada uma esta: o macOS devolve '<redacted>' no lugar do nome de toda
    rede que ele enxerga no ar, a menos que o app tenha permissao de
    Localizacao. Entao o palpite de faixa sai do NOME, e vai marcado como
    palpite."""
    if WINDOWS:
        saida = sh(["netsh", "wlan", "show", "profiles"], timeout=20)
        nomes = []
        for linha in saida.splitlines():
            if ":" not in linha:
                continue
            # o rotulo real e "Todos os Perfis de Usuario" / "All User Profile",
            # nunca a palavra solta: comparar por igualdade nao casa com nenhum
            # dos dois idiomas
            # _simples e nao _campo: _campo so conhece os campos do app
            # (ssid, canal, sinal...), e devolve None para qualquer outro
            # rotulo, inclusive este
            rotulo = _simples(linha.rsplit(":", 1)[0])
            # "perfi" cobre perfil E perfis: o rotulo em portugues esta no
            # plural ("Todos os Perfis de Usuario") e "perfil" nao casaria
            if "perfi" in rotulo or "profile" in rotulo:
                n = linha.rsplit(":", 1)[1].strip()
                if n and n not in nomes:
                    nomes.append(n)
    else:
        saida = sh(["networksetup", "-listpreferredwirelessnetworks",
                    _iface_padrao() or "en0"], timeout=15)
        nomes = [l.strip() for l in saida.splitlines()[1:] if l.strip()]

    fora = []
    for i, n in enumerate(nomes):
        provavel5 = bool(re.search(r"(^|[^0-9a-z])5\s*g|5ghz|_5$|-5$|\b5g\b",
                                   n, re.I))
        fora.append({"ssid": n, "provavel_5ghz": provavel5, "ordem": i})
    # As que parecem de 5 GHz primeiro, porque sao o alvo do botao. Dentro de
    # cada grupo vale a ordem que o sistema deu, que e a de prioridade (grosso
    # modo, as mais usadas primeiro) - ordenar por nome jogaria a rede da casa
    # no meio de quarenta redes de academia e de motel.
    fora.sort(key=lambda x: (not x["provavel_5ghz"], x["ordem"]))
    return fora


def _nome_adaptador(d):
    """Nome da interface como o netsh a chama. Quase sempre 'Wi-Fi', mas quem
    manda e o que a maquina reportou."""
    return ((d.get("rede") or {}).get("interface")
            or (d.get("link") or {}).get("interface") or "Wi-Fi")


def _app_ou_comando(aid, rotulo, explica, cmd_win, desfaz=None, aviso=None):
    """No macOS estas acoes rodam com um clique. No Windows todas exigem
    prompt de administrador, e o app nao pede a senha de ninguem.

    Entao no Windows elas nao aparecem como botao: um botao azul que sempre
    responde 'precisa de administrador' e pior do que nao existir. Viram a
    linha de comando pronta, com o aviso de como abrir o prompt."""
    if not WINDOWS:
        return _acao("app", aid, rotulo, explica, desfaz=desfaz, aviso=aviso)
    return _acao("comando", aid, rotulo,
                 explica + " No Windows isto exige administrador, e o app nao "
                           "pede a sua senha: copie a linha abaixo, abra o "
                           "Prompt de Comando como administrador (botao "
                           "direito, 'Executar como administrador') e cole.",
                 desfaz=desfaz, aviso=aviso, comando=cmd_win)


def _painel(d):
    rot = d.get("roteador") or {}
    rede = d.get("rede") or {}
    return rot.get("url_admin") or (
        "http://%s" % rede["gateway"] if rede.get("gateway") else None)


# ---- as acoes que o app executa -------------------------------------------
# Lista fechada. Cada entrada e uma funcao que recebe o laudo e devolve
# (ok, mensagem). Nada aqui monta comando a partir de texto do navegador.

def _ex_dns_trocar(d):
    melhor = (d.get("dns") or {}).get("melhor_ip")
    if not melhor:
        return False, "esta medição não elegeu um DNS mais rápido"
    # O botao so aparece quando a diferenca e maior que o espalhamento da
    # rede. A checagem se repete aqui porque a porta de entrada do que muda
    # ajuste de sistema nao confia no que a pagina mandou.
    #
    # Exige True, nao "diferente de False": laudo antigo nao tem o campo, e
    # medicao que nao provou a diferenca nao autoriza mexer no sistema.
    # Ausencia de prova nao e prova.
    if (d.get("dns") or {}).get("separado") is not True:
        return False, ("esta medição não mostrou diferença maior que a "
                       "variação da própria rede: meça de novo antes de trocar")
    servidores = PARES_DNS.get(melhor, [melhor])
    svc = servico_wifi()
    if WINDOWS:
        return False, "no Windows isso precisa de administrador: use o comando"
    antes = dns_atual(svc)
    rc, _, err = rodar(["networksetup", "-setdnsservers", svc] + servidores)
    if rc != 0:
        return False, err or "o sistema recusou a mudança"
    _gravar_estado("dns_antes", antes)
    rodar(["dscacheutil", "-flushcache"], timeout=15)
    return True, ("DNS de %s agora é %s. O valor anterior (%s) ficou guardado "
                  "para o botão de desfazer"
                  % (svc, juntar(servidores),
                     juntar(antes) if antes else "o do roteador"))


def _ex_dns_voltar(d):
    svc = servico_wifi()
    if WINDOWS:
        return False, "no Windows isso precisa de administrador: use o comando"
    antes = _ler_estado().get("dns_antes")
    alvo = list(antes) if antes else ["Empty"]
    rc, _, err = rodar(["networksetup", "-setdnsservers", svc] + alvo)
    if rc != 0:
        return False, err or "o sistema recusou a mudança"
    rodar(["dscacheutil", "-flushcache"], timeout=15)
    if antes:
        return True, "DNS de %s voltou para %s, como estava" % (svc, juntar(antes))
    return True, ("DNS de %s voltou para o que o roteador entrega, que era "
                  "como estava" % svc)


def _ex_dns_limpar(d):
    if WINDOWS:
        rc, _, err = rodar(["ipconfig", "/flushdns"])
        if rc != 0:
            return False, err or "o sistema recusou"
        return True, "cache de DNS limpo"
    rc, _, err = rodar(["dscacheutil", "-flushcache"], timeout=15)
    if rc != 0:
        return False, err or "o sistema recusou"
    # o killall -HUP mDNSResponder completaria a limpeza, mas o mDNSResponder
    # roda como root: sem senha nao da, e eu nao vou pedir a sua senha.
    return (True, "cache do dscacheutil limpo. A parte do mDNSResponder "
                  "precisa de administrador e ficou de fora")


def _ex_radio_reconectar(d):
    iface = _iface_padrao() or "en0"
    if WINDOWS:
        return False, "no Windows isso precisa de administrador: use o comando"
    rc, _, err = rodar(["networksetup", "-setairportpower", iface, "off"])
    if rc != 0:
        return False, err or "o sistema recusou desligar o rádio"
    time.sleep(4)
    rc2, _, err2 = rodar(["networksetup", "-setairportpower", iface, "on"])
    if rc2 != 0:
        return (False, "o rádio foi desligado mas não voltou: %s. Religue no "
                       "ícone do Wi-Fi na barra de menus"
                % (err2 or "erro desconhecido"))
    # vale esperar a reassociacao antes de dizer que deu certo
    for _ in range(12):
        time.sleep(1)
        if sh(["ipconfig", "getifaddr", iface], timeout=8).strip():
            return True, "rádio reconectado"
    return (True, "rádio religado, mas ainda sem endereço IP. Espere alguns "
                  "segundos e meça de novo")


def _ex_mtu_ajustar(d):
    mtu = (d.get("mtu") or {})
    alvo = mtu.get("mtu_caminho")
    if not alvo or not (1280 <= int(alvo) <= 1500):
        return False, "esta medição não achou um MTU de caminho utilizável"
    iface = _iface_padrao() or "en0"
    if WINDOWS:
        return False, "no Windows isso precisa de administrador: use o comando"
    m = re.search(r"Current Setting:\s*(\d+)",
                  sh(["networksetup", "-getMTU", iface], timeout=12))
    rc, _, err = rodar(["networksetup", "-setMTU", iface, str(int(alvo))])
    if rc != 0:
        return False, err or "o sistema recusou a mudança"
    _gravar_estado("mtu_antes", int(m.group(1)) if m else None)
    return True, "MTU de %s ajustado para %s" % (iface, int(alvo))


def _ex_mtu_auto(d):
    iface = _iface_padrao() or "en0"
    if WINDOWS:
        return False, "no Windows isso precisa de administrador: use o comando"
    antes = _ler_estado().get("mtu_antes")
    if antes and antes != 1500:
        # havia um MTU posto a mao antes do app mexer: devolve aquele, nao o padrao
        rc, _, err = rodar(["networksetup", "-setMTU", iface, str(int(antes))])
        if rc == 0:
            return True, "MTU de %s voltou para %s, como estava" % (iface, int(antes))
    rc, _, err = rodar(["networksetup", "-setMTUAndMediaAutomatically", iface])
    if rc != 0:
        return False, err or "o sistema recusou a mudança"
    return True, "MTU de %s voltou para automático" % iface


def _ex_abrir_roteador(d):
    url = _painel(d)
    if not url:
        return False, "esta medição não achou o endereço do roteador"
    # quem digita a senha do painel e voce, no seu navegador. O app so abre.
    rodar(["open", url] if not WINDOWS else ["cmd", "/c", "start", "", url])
    return True, "abri %s no seu navegador" % url


def _ex_abrir_ajustes_rede(d):
    if WINDOWS:
        rodar(["cmd", "/c", "start", "", "ms-settings:network-wifi"])
        return True, "abri os ajustes de rede do Windows"
    rodar(["open", AJUSTES_REDE])
    return True, "abri os Ajustes de Rede"


def _ex_abrir_localizacao(d):
    if WINDOWS:
        return False, "isso e so do macOS"
    rodar(["open", AJUSTES_LOCAL])
    return (True, "abri Privacidade e Segurança. Ligue a Localização para "
                  "'Diagnóstico Wi-Fi' e meça de novo")


ACOES_EXEC = {
    "dns_trocar": _ex_dns_trocar,
    "dns_voltar": _ex_dns_voltar,
    "dns_limpar": _ex_dns_limpar,
    "radio_reconectar": _ex_radio_reconectar,
    "mtu_ajustar": _ex_mtu_ajustar,
    "mtu_auto": _ex_mtu_auto,
    "abrir_roteador": _ex_abrir_roteador,
    "abrir_ajustes_rede": _ex_abrir_ajustes_rede,
    "abrir_localizacao": _ex_abrir_localizacao,
}


def trocar_de_rede(ssid):
    """Conecta a uma rede que esta maquina JA conhece. A chave sai do
    chaveiro do sistema: o app nao pede, nao recebe e nao guarda senha de
    Wi-Fi. Por isso o ssid e validado contra a lista de redes conhecidas em
    vez de ser usado como veio do navegador."""
    conhecidas = [r["ssid"] for r in redes_conhecidas()]
    if ssid not in conhecidas:
        return False, "essa rede não está na lista de redes conhecidas"
    iface = _iface_padrao() or "en0"
    if WINDOWS:
        rc, out, err = rodar(["netsh", "wlan", "connect", "name=%s" % ssid],
                             timeout=30)
    else:
        rc, out, err = rodar(["networksetup", "-setairportnetwork", iface, ssid],
                             timeout=40)
    if rc != 0:
        return False, err or out or "o sistema recusou a troca"
    if out and "could not find" in out.lower():
        return False, "a rede %s não está ao alcance agora" % ssid
    for _ in range(15):
        time.sleep(1)
        if WINDOWS:
            if win_gateway_atual():
                break
        elif sh(["ipconfig", "getifaddr", iface], timeout=8).strip():
            break
    link = probe_link(amostras=1, pausa=0.0)
    banda = link.get("banda")
    canal = link.get("canal")
    if banda:
        return True, "conectado em %s, canal %s (%s)" % (ssid, canal, banda)
    return True, "conectado em %s" % ssid


def executar_acao(aid, ssid=None):
    """Porta de entrada unica. So aceita nome de acao que exista aqui."""
    d = _ultimo_laudo()
    if aid == "rede_trocar":
        return trocar_de_rede(ssid or "")
    fn = ACOES_EXEC.get(aid)
    if not fn:
        return False, "ação desconhecida"
    try:
        return fn(d)
    except Exception as e:
        return False, "falhou: %s" % e


def _ultimo_laudo():
    ex = EXEC_ATUAL.get("ex")
    if ex and getattr(ex, "dados", None):
        return ex.dados
    try:
        with open(os.path.join(pasta_saida(), "ultimo-laudo.json"),
                  encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# ---- o que oferecer para cada achado --------------------------------------

def _acao(tipo, aid, rotulo, explica, desfaz=None, comando=None, aviso=None,
          passos=None):
    a = {"tipo": tipo, "id": aid, "rotulo": rotulo, "explica": explica}
    if desfaz:
        a["desfaz"] = desfaz
    if comando:
        a["comando"] = comando
    if aviso:
        a["aviso"] = aviso
    if passos:
        a["passos"] = passos
    return a


def _acao_painel(d, para_que):
    url = _painel(d)
    if not url:
        return None
    return _acao("abrir", "abrir_roteador", "Abrir o painel do roteador",
                 "Abre %s no seu navegador, na tela de entrada. A senha do "
                 "painel é sua: você digita no navegador, não aqui. O app "
                 "nunca entra no roteador. %s" % (url, para_que))


def _acao_canal(d, melhor):
    passos = [
        "Entre no painel do roteador (botão acima) com a senha dele.",
        "Procure Wireless, Rede sem fio ou Wi-Fi.",
        "Troque o campo Canal de Automático para %s." % melhor,
        "Salve. O roteador reinicia o rádio e a conexão cai por alguns segundos.",
        "Volte aqui e clique em Medir de novo: a tabela de antes e depois "
        "dirá se o canal %s rendeu de verdade." % melhor,
    ]
    return _acao("voce", "canal_%s" % melhor,
                 "Trocar o canal para %s, no roteador" % melhor,
                 "Essa é a correção de maior efeito aqui, e é a que o app não "
                 "pode fazer por você: canal se muda dentro do roteador, com a "
                 "senha do painel.", passos=passos)


def _cmd_dns(d):
    melhor = (d.get("dns") or {}).get("melhor_ip")
    if not melhor:
        return None
    srv = PARES_DNS.get(melhor, [melhor])
    if WINDOWS:
        v4 = [s for s in srv if ":" not in s]
        return ('netsh interface ip set dns name="Wi-Fi" static %s\n'
                'netsh interface ip add dns name="Wi-Fi" %s index=2'
                % (v4[0], v4[1] if len(v4) > 1 else v4[0]))
    return "networksetup -setdnsservers %s %s" % (servico_wifi(), " ".join(srv))


def acoes_para(codigo, d):
    """As correcoes oferecidas para um achado, com os valores desta medicao
    ja preenchidos."""
    out = []
    scan = d.get("scan") or {}
    link = d.get("link") or {}
    dns = d.get("dns") or {}
    mtu = d.get("mtu") or {}
    banda = link.get("banda")
    rec = (scan.get("recomendacao_24") if banda == "2.4GHz"
           else scan.get("recomendacao_5")) or {}
    melhor_canal = rec.get("melhor")
    ad = _nome_adaptador(d)

    def painel(para_que):
        a = _acao_painel(d, para_que)
        if a:
            out.append(a)

    if codigo in ("canal", "vizinhos", "jitter", "perda", "dns_incerto"):
        if melhor_canal:
            painel("É aqui que se troca o canal.")
            out.append(_acao_canal(d, melhor_canal))
        out.append(_app_ou_comando("radio_reconectar",
                         "Reconectar o Wi-Fi %s" % DESTA_MAQUINA,
                         "Desliga e religa o rádio. Serve para o caso de "
                         "a máquina ter ficado presa numa antena ruim ou num "
                         "canal velho: ao voltar, ela escolhe de novo.",
                         aviso="A conexão cai por uns 5 segundos.",
                         desfaz="Nada a desfazer: ele reconecta sozinho.",
                         cmd_win=CMD_RADIO % (ad, ad)))

    if codigo in ("sinal_ruim", "sinal_fraco"):
        out.append(_acao("abrir", "ir_mapa", "Mapear a casa",
                         "Sinal fraco é um problema de lugar, não de ajuste: "
                         "nenhum botão aqui aumenta a potência do roteador. O "
                         "mapa mede cômodo a cômodo em 10 a 15 segundos e diz "
                         "se basta mudar o roteador de lugar ou se o caso pede "
                         "repetidor."))
        out.append(_app_ou_comando("radio_reconectar",
                         "Reconectar o Wi-Fi %s" % DESTA_MAQUINA,
                         "Se houver mais de uma antena na casa, a máquina "
                         "costuma grudar na primeira que pegou, mesmo depois "
                         "de você andar. Religar o rádio força uma nova "
                         "escolha.",
                         aviso="A conexão cai por uns 5 segundos.",
                         desfaz="Nada a desfazer: ele reconecta sozinho.",
                         cmd_win=CMD_RADIO % (ad, ad)))
        out.append(_acao("voce", "reposicionar", "Mudar o roteador de lugar",
                         "O que mais rende, e é de graça.",
                         passos=[
                             "Tire o roteador de dentro de armário, estante "
                             "fechada ou atrás da TV.",
                             "Deixe-o alto e no meio da casa, não num canto.",
                             "Afaste-o de micro-ondas, telefone sem fio e caixa "
                             "de metal.",
                             "Meça de novo no mesmo lugar de antes, para a "
                             "comparação valer.",
                         ]))

    if codigo == "banda_24":
        conhecidas = redes_conhecidas()
        if conhecidas:
            out.append(_acao("rede", "rede_trocar",
                             "Mudar para a rede de 5 GHz",
                             "A faixa de 5 GHz é menos disputada e mais rápida. "
                             "Se o seu roteador tiver uma rede separada para "
                             "ela, escolha abaixo e o app conecta: a senha sai "
                             "do chaveiro do sistema, o app não pede nem vê "
                             "senha de Wi-Fi.",
                             aviso="%s não me deixa ver quais redes estão " % O_SISTEMA +
                                   "ao alcance nem em que faixa cada uma esta, "
                                   "porque esconde os nomes das redes do ar. A "
                                   "marca '5 GHz?' é palpite pelo nome. Depois "
                                   "de conectar, o app diz em que faixa caiu de "
                                   "verdade.",
                             desfaz="Escolher a rede anterior na mesma lista."))
        painel("Se não houver rede de 5 GHz, é aqui que se liga.")

    if codigo in ("gw_gargalo", "gw_pesa"):
        out.append(_acao("voce", "reiniciar_roteador", "Reiniciar o roteador",
                         "Primeiro passo antes de culpar o aparelho: roteador "
                         "doméstico com semanas ligado acumula tabela de "
                         "conexão e fica lento. Não precisa de senha.",
                         passos=[
                             "Tire o roteador da tomada.",
                             "Espere 30 segundos.",
                             "Religue e espere a luz de internet estabilizar.",
                             "Meça de novo aqui: se o ping ao roteador cair "
                             "para 1 a 5 ms, era isso.",
                         ]))
        painel("Vale conferir se há firmware novo.")

    if codigo in ("bufferbloat", "bufferbloat_medio"):
        painel("É aqui que se liga o QoS, se existir.")
        out.append(_acao("voce", "sqm", "Ligar o controle de fila (QoS/SQM)",
                         "Bufferbloat se resolve limitando a fila do roteador. "
                         "Firmware de fábrica às vezes tem isso como QoS, "
                         "Controle de banda ou Smart Queue.",
                         passos=[
                             "No painel, procure QoS, Controle de banda ou SQM.",
                             "Se houver SQM com fq_codel ou CAKE, ligue.",
                             "Se houver só QoS por limite, defina 85 a 90 por "
                             "cento da sua velocidade real medida aqui.",
                             "Meca de novo no modo completo: o aumento de "
                             "latência sob carga deve cair.",
                         ]))

    if codigo in ("dns_lento", "dns_roteador"):
        melhor = dns.get("melhor_ip")
        if melhor:
            srv = PARES_DNS.get(melhor, [melhor])
            out.append(_app_ou_comando("dns_trocar",
                             "Trocar o DNS para %s" % (dns.get("melhor") or melhor),
                             "Troca o DNS %s para %s e limpa o cache. "
                             "Vale só para esta máquina; os outros aparelhos "
                             "da casa continuam como estão. Para a casa "
                             "inteira, o ajuste é no roteador."
                             % (DESTA_MAQUINA, juntar(srv)),
                             desfaz="O botão 'Desfazer a troca de DNS', logo "
                                    "abaixo.",
                             cmd_win=_cmd_dns(d)))
            atuais = (d.get("rede") or {}).get("dns") or []
            out.append(_app_ou_comando("dns_voltar", "Desfazer a troca de DNS",
                             "Devolve exatamente o que estava antes do app "
                             "mexer: %s. Não é o padrão de fábrica, é o seu "
                             "valor anterior."
                             % (juntar(atuais[:3]) if atuais
                                else "o DNS que o roteador entrega"),
                             cmd_win=CMD_DNS_VOLTAR % ad))
        out.append(_acao("app", "dns_limpar", "Limpar o cache de DNS",
                         "Útil quando um site específico não abre mas os outros "
                         "abrem."))

    if codigo == "mtu":
        alvo = mtu.get("mtu_caminho")
        if alvo:
            out.append(_app_ou_comando("mtu_ajustar",
                             "Ajustar o MTU %s para %s" % (DESTA_MAQUINA, alvo),
                             "Alinha a interface ao que o caminho realmente "
                             "aceita. Economiza alguns milissegundos no início "
                             "de cada conexão. Vale só para esta máquina, e o "
                             "sistema já se adapta sozinho: isso é "
                             "refinamento, não conserto.",
                             desfaz="O botão 'Voltar o MTU para automático'.",
                             cmd_win=CMD_MTU % (ad, int(alvo))))
            out.append(_app_ou_comando("mtu_auto", "Voltar o MTU para automático",
                             "Desfaz o botão de cima.",
                             cmd_win=CMD_MTU % (ad, 1500)))
        painel("O ajuste que vale para a casa inteira é aqui, no MTU do WAN.")

    if codigo == "roteador_antigo":
        out.append(_acao("voce", "trocar_roteador", "Trocar o roteador",
                         "Nenhum ajuste compensa hardware dessa geração. O que "
                         "procurar, em ordem de importância:",
                         passos=[
                             "Dual-band de verdade: 2,4 e 5 GHz ao mesmo tempo.",
                             "Wi-Fi 5 (ac) serve; Wi-Fi 6 (ax) dura mais.",
                             "Portas de 1 Gbps, não de 100 Mbps.",
                             "Se a casa for grande ou tiver parede de concreto, "
                             "sistema em malha em vez de um roteador só.",
                             "Antes de comprar, meça aqui e guarde: depois da "
                             "troca o app mostra o antes e depois.",
                         ]))

    if codigo in ("rota_isp", "upload_baixo", "upload_apertado", "ipv6"):
        out.append(_acao("voce", "operadora", "Falar com a operadora",
                         "Isso não está na sua casa e nenhum roteador novo "
                         "corrige. O que ter em mãos na ligação:",
                         passos=[
                             "A velocidade que você paga, do contrato.",
                             "O que foi medido aqui, com data e hora.",
                             "Que o teste usou três servidores diferentes, "
                             "então não é 'problema do site'.",
                             "Peça número de protocolo.",
                         ]))

    if codigo in ("sinal_ruim", "sinal_fraco", "canal", "vizinhos") \
            and not WINDOWS and not (d.get("link") or {}).get("ssid_visivel"):
        out.append(_acao("app", "abrir_localizacao",
                         "Liberar o nome das redes (Localização)",
                         "O macOS esconde o nome de toda rede Wi-Fi de quem não "
                         "tem permissão de Localização. Com ela ligada, o app "
                         "passa a dizer QUAL vizinho está atrapalhando e qual "
                         "antena atendeu cada cômodo no mapa. Abre o painel de "
                         "privacidade; quem autoriza é você.",
                         desfaz="Desligar a permissão no mesmo painel."))

    return out


def correcoes(d):
    """Junta as correcoes de todos os achados, sem repetir acao, e sempre
    com o fecho: medir de novo para saber se funcionou."""
    # Uma acao aparece uma vez so. "Abrir o painel do roteador" serve a cinco
    # achados diferentes, e cinco botoes identicos na tela viram ruido.
    #
    # Mas sumir com a acao deixa o achado seguinte aparentemente sem conserto,
    # como se o app nao soubesse o que fazer. Entao o bloco que perdeu tudo
    # para um anterior diz onde a acao foi parar, em vez de ficar vazio.
    dono = {}
    blocos = []
    for a in ((d.get("veredito") or {}).get("achados") or []):
        if a.get("severidade") == "ok":
            continue
        acoes, remetido = [], None
        for ac in acoes_para(a.get("codigo") or "", d):
            chave = (ac["tipo"], ac["id"])
            if chave in dono:
                remetido = remetido or dono[chave]
                continue
            dono[chave] = a.get("titulo")
            acoes.append(ac)
        if acoes:
            blocos.append({"codigo": a.get("codigo"), "titulo": a.get("titulo"),
                           "severidade": a.get("severidade"), "acoes": acoes})
        elif remetido:
            blocos.append({"codigo": a.get("codigo"), "titulo": a.get("titulo"),
                           "severidade": a.get("severidade"), "acoes": [],
                           "ja_em": remetido})
    return {"blocos": blocos,
            "redes_conhecidas": redes_conhecidas() if any(
                ac["id"] == "rede_trocar"
                for b in blocos for ac in b["acoes"]) else []}


# --------------------------------------------------------------------------
# servidor
# --------------------------------------------------------------------------
EXEC_ATUAL = {"ex": None}

# Senha de uma sessao so, sorteada a cada abertura do app.
#
# Ela existe porque as correcoes mudam a configuracao de rede desta maquina,
# e quem dispara uma correcao e uma pagina de navegador. Sem isso, qualquer
# site aberto numa outra aba poderia chamar
# http://localhost:8777/api/corrigir e mexer na sua rede sem voce saber: o
# navegador manda o pedido mesmo vindo de outro site. O que ele NAO consegue
# e LER a resposta de outra origem, e por isso nao descobre este valor, que
# so e escrito dentro da propria pagina do app.
TOKEN = secrets.token_urlsafe(18)

# Rotas que mudam algo e por isso exigem o token.
ROTAS_PROTEGIDAS = ("/api/corrigir", "/api/sair")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _envia(self, corpo, tipo="application/json; charset=utf-8", codigo=200):
        if isinstance(corpo, str):
            corpo = corpo.encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(corpo)
        except Exception:
            pass

    def do_GET(self):
        caminho = self.path.split("?")[0]
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

        if caminho in ROTAS_PROTEGIDAS:
            # comparacao de tamanho fixo, para nao vazar o token pelo tempo
            if not secrets.compare_digest((q.get("t") or [""])[0], TOKEN):
                return self._envia(json.dumps(
                    {"ok": False, "motivo": "pedido sem a senha da sessao"}),
                    codigo=403)

        if caminho in ("/", "/index.html"):
            try:
                with open(os.path.join(AQUI, "ui.html"), encoding="utf-8") as f:
                    pagina = f.read().replace("__TOKEN__", TOKEN)
                return self._envia(pagina, "text/html; charset=utf-8")
            except Exception:
                return self._envia("<h1>ui.html não encontrado</h1>",
                                   "text/html; charset=utf-8", 500)

        if caminho == "/api/iniciar":
            completo = "completo=1" in self.path
            atual = EXEC_ATUAL["ex"]
            if atual and not atual.pronto:
                return self._envia(json.dumps({"ok": False, "motivo": "ja rodando"}))
            ex = Execucao(completo=completo)
            EXEC_ATUAL["ex"] = ex
            threading.Thread(target=executar, args=(ex,), daemon=True).start()
            return self._envia(json.dumps({"ok": True}))

        if caminho == "/api/ping":
            return self._envia(json.dumps({"app": MARCA, "versao": VERSION}))

        # ---- mapa da casa ----
        if caminho == "/api/mapa/medir":
            if MAPA["medindo"]:
                return self._envia(json.dumps({"ok": False, "motivo": "ja medindo"}))
            nome = (q.get("local") or [""])[0].strip()
            if not nome:
                nome = "Ponto %d" % (len(MAPA["pontos"]) + 1)
            MAPA["medindo"] = True
            try:
                ponto = probe_ponto(nome[:40])
            finally:
                MAPA["medindo"] = False
            with MAPA["lock"]:
                MAPA["pontos"].append(ponto)
                salvar_mapa(MAPA["pontos"])
            return self._envia(json.dumps({"ok": True, "ponto": ponto},
                                          default=str))

        if caminho == "/api/mapa/estado":
            with MAPA["lock"]:
                pontos = list(MAPA["pontos"])
            return self._envia(json.dumps(
                {"pontos": pontos, "medindo": MAPA["medindo"],
                 "veredito": veredito_mapa(pontos) if pontos else None},
                default=str))

        if caminho == "/api/mapa/apagar":
            alvo = (q.get("i") or [""])[0]
            with MAPA["lock"]:
                if alvo == "tudo":
                    MAPA["pontos"] = []
                else:
                    try:
                        MAPA["pontos"].pop(int(alvo))
                    except Exception:
                        pass
                salvar_mapa(MAPA["pontos"])
            return self._envia(json.dumps({"ok": True}))

        if caminho == "/api/corrigir":
            aid = (q.get("a") or [""])[0]
            ssid = (q.get("ssid") or [""])[0]
            ok, msg = executar_acao(aid, ssid)
            return self._envia(json.dumps({"ok": ok, "mensagem": msg}))

        if caminho == "/api/estado":
            ex = EXEC_ATUAL["ex"]
            if not ex:
                return self._envia(json.dumps({"ocioso": True}))
            return self._envia(json.dumps(ex.estado(), default=str))

        if caminho == "/api/sair":
            self._envia(json.dumps({"ok": True}))
            threading.Thread(target=lambda: (time.sleep(0.4), os._exit(0)),
                             daemon=True).start()
            return

        return self._envia(json.dumps({"erro": "rota desconhecida"}), codigo=404)


MARCA = "diagnostico-wifi"


def instancia_viva(inicio=8777, fim=8817):
    """Procura um app ja aberto e devolve a porta dele.

    Sem isto cada clique no icone sobe um servidor novo numa porta nova e o
    anterior fica rodando para sempre: achei tres instancias de ontem vivas na
    maquina. Agora a segunda abertura so traz a primeira para a frente."""
    for p in range(inicio, fim):
        try:
            c = socket.create_connection(("127.0.0.1", p), timeout=0.15)
        except Exception:
            continue
        try:
            c.sendall(b"GET /api/ping HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            # um recv só costuma trazer apenas os cabeçalhos; a marca esta no
            # corpo, que chega no pacote seguinte
            resp = b""
            c.settimeout(0.4)
            while len(resp) < 2048:
                pedaco = c.recv(1024)
                if not pedaco:
                    break
                resp += pedaco
                if MARCA.encode() in resp:
                    break
            if MARCA.encode() in resp:
                return p
        except Exception:
            pass
        finally:
            try:
                c.close()
            except Exception:
                pass
    return 0


def porta_livre(inicio=8777):
    for p in range(inicio, inicio + 40):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            s.close()
            return p
        except Exception:
            try:
                s.close()
            except Exception:
                pass
    return 0


def main():
    args = sys.argv[1:]

    if "--monitor" in args:
        i = args.index("--monitor")
        intervalo = int(args[i + 1]) if len(args) > i + 1 else 180
        minutos = 300
        if "--minutes" in args:
            j = args.index("--minutes")
            minutos = int(args[j + 1]) if len(args) > j + 1 else 300
        destino = os.path.join(SAIDA, "monitor.csv")
        print("  monitor: amostra a cada %ds por %d min -> %s" % (intervalo, minutos, destino))
        print("  Ctrl+C para parar\n")
        try:
            monitorar(intervalo, minutos, destino)
        except KeyboardInterrupt:
            print("\n  interrompido. dados em %s" % destino)
        return

    if "--autoteste" in args:
        autoteste()
        return

    if "--mapa" in args:
        print("\n  MAPA DA CASA")
        print("  Vá até cada cômodo, digite o nome e tecle Enter.")
        print("  Fique parado do começo ao fim da medição (10 a 15 s).")
        print("  Enter vazio encerra e imprime o resultado.\n")
        gw = gateway_atual()
        try:
            while True:
                try:
                    nome = input("  onde você está? ").strip()
                except EOFError:
                    break
                if not nome:
                    break
                sys.stdout.write("  medindo... ")
                sys.stdout.flush()
                ponto = probe_ponto(nome[:40], gw)
                MAPA["pontos"].append(ponto)
                print("%s dBm%s · link %s Mbps · %s"
                      % (ponto["sinal"],
                         (" · SNR %s dB" % ponto["snr"])
                         if ponto.get("snr") is not None else "",
                         ponto["taxa"], NOME_CLASSE.get(ponto["classe"], "?")))
        except KeyboardInterrupt:
            print()
        if not MAPA["pontos"]:
            print("  nenhum ponto medido.\n")
            return
        v = veredito_mapa(MAPA["pontos"])
        print("\n" + "-" * 68)
        print("  %s%s%s" % (C["b"], v["titulo"].upper(), C["r"]))
        print("-" * 68)
        for linha in quebrar(v["texto"], 64):
            print("  " + linha)
        print()
        for linha in quebrar(v["acao"], 64):
            print("  %s%s%s" % (C["azul"], linha, C["r"]))
        for n in v.get("notas") or []:
            print()
            for linha in quebrar(n, 64):
                print("  %s%s%s" % (C["dim"], linha, C["r"]))
        print("\n  %-18s %8s %8s %10s   %s"
              % ("PONTO", "SINAL", "SNR", "LINK", "NÍVEL"))
        for pt in v["ordenados"]:
            print("  %-18s %8s %8s %10s   %s"
                  % (pt["nome"][:18], pt["sinal"], pt["snr"], pt["taxa"],
                     NOME_CLASSE.get(pt["classe"], "?")))
        destino = salvar_mapa(MAPA["pontos"])
        if destino:
            print("\n  mapa salvo em: %s\n" % destino)
        return

    if "--cli" in args:
        ex = Execucao(completo="--full" in args)
        print("\n  medindo%s..." % (" (completo, ~4 min)" if ex.completo else " (~1 min)"))

        # A barra de progresso só faz sentido num terminal de verdade. Se a
        # saída estiver sendo redirecionada, uma linha por passo basta.
        interativo = sys.stdout.isatty()

        def tick():
            visto = None
            while not ex.pronto:
                e = ex.estado()
                if interativo:
                    sys.stdout.write("\r  [%d/%d] %-44s"
                                     % (e["passo"], e["total"], e["rotulo"]))
                    sys.stdout.flush()
                elif e["rotulo"] != visto:
                    visto = e["rotulo"]
                    print("  [%d/%d] %s" % (e["passo"], e["total"], e["rotulo"]))
                time.sleep(0.4)
            if interativo:
                sys.stdout.write("\r" + " " * 60 + "\r")

        t = threading.Thread(target=tick, daemon=True)
        t.start()
        executar(ex)
        time.sleep(0.6)
        if ex.erro:
            print("  erro: %s" % ex.erro)
            return
        imprimir_cli(ex.dados)
        destino = os.path.join(SAIDA, "ultimo-laudo.json")
        with open(destino, "w") as f:
            json.dump(ex.dados, f, indent=2, ensure_ascii=False, default=str)
        print("  laudo completo em: %s\n" % destino)
        return

    ja = instancia_viva()
    if ja:
        url = "http://127.0.0.1:%d/" % ja
        print("\n  o app já está aberto em %s" % url)
        if "--noopen" not in args:
            webbrowser.open(url)
        return

    porta = porta_livre()
    if not porta:
        print("  não achei porta livre")
        return
    srv = ThreadingHTTPServer(("127.0.0.1", porta), Handler)
    url = "http://127.0.0.1:%d/" % porta
    print("\n  Diagnostico Wi-Fi v%s" % VERSION)
    print("  abrindo %s" % url)
    print("  (feche esta janela do terminal para encerrar o app)\n")
    if "--noopen" not in args:
        threading.Thread(target=lambda: (time.sleep(0.8), webbrowser.open(url)),
                         daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  encerrado")


if __name__ == "__main__":
    main()
