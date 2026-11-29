# -*- coding: utf-8 -*-
"""Gera o icone do app sem dependencia nenhuma: escreve PNG na mao
(zlib + struct) e desenha as ondas de Wi-Fi com supersampling."""
import math, os, struct, zlib

def escrever_png(caminho, w, h, linhas):
    raw = b"".join(b"\x00" + bytes(v for px in linha for v in px) for linha in linhas)
    def bloco(tipo, dados):
        c = tipo + dados
        return struct.pack(">I", len(dados)) + c + struct.pack(">I", zlib.crc32(c) & 0xffffffff)
    cab = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    with open(caminho, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", cab)
                + bloco(b"IDAT", zlib.compress(raw, 9)) + bloco(b"IEND", b""))

def mistura(fundo, frente, a):
    return tuple(int(round(fundo[i] * (1 - a) + frente[i] * a)) for i in range(3))

def desenhar(tamanho, ss=4):
    """Quadrado arredondado azul-aco com as ondas em branco."""
    N = tamanho * ss
    margem = N * 0.085
    raio = N * 0.225
    lado = N - 2 * margem

    # centro das ondas, perto da base
    cx = N / 2.0
    cy = margem + lado * 0.76
    arcos = [(lado * 0.175, lado * 0.055),
             (lado * 0.295, lado * 0.058),
             (lado * 0.415, lado * 0.061)]
    raio_ponto = lado * 0.055
    abertura = math.radians(52)  # meia-abertura do leque

    AZUL_TOPO = (23, 96, 150)
    AZUL_BASE = (11, 58, 94)
    BRANCO = (255, 255, 255)

    acc = [[[0.0, 0.0, 0.0, 0.0] for _ in range(tamanho)] for _ in range(tamanho)]

    for sy in range(N):
        for sx in range(N):
            x, y = sx + 0.5, sy + 0.5

            # dentro do quadrado arredondado?
            dx = max(margem + raio - x, 0, x - (N - margem - raio))
            dy = max(margem + raio - y, 0, y - (N - margem - raio))
            if x < margem or x > N - margem or y < margem or y > N - margem:
                dentro = False
            elif dx > 0 and dy > 0:
                dentro = (dx * dx + dy * dy) <= raio * raio
            else:
                dentro = True
            if not dentro:
                continue

            t = (y - margem) / lado
            cor = mistura(AZUL_TOPO, AZUL_BASE, max(0.0, min(1.0, t)))

            vx, vy = x - cx, y - cy
            d = math.hypot(vx, vy)

            glifo = False
            if d <= raio_ponto:
                glifo = True
            elif vy < 0:
                ang = math.atan2(-vy, vx)          # 0 = direita, pi/2 = cima
                if abs(ang - math.pi / 2) <= abertura:
                    for r, esp in arcos:
                        if abs(d - r) <= esp / 2:
                            glifo = True
                            break
            if glifo:
                cor = BRANCO

            cel = acc[sy // ss][sx // ss]
            cel[0] += cor[0]; cel[1] += cor[1]; cel[2] += cor[2]; cel[3] += 255.0

    n = float(ss * ss)
    linhas = []
    for fy in range(tamanho):
        linha = []
        for fx in range(tamanho):
            r, g, b, a = acc[fy][fx]
            if a <= 0:
                linha.append((0, 0, 0, 0))
            else:
                linha.append((int(round(r / (a / 255.0) / 255.0 * 255)) if a else 0,
                              int(round(g / (a / 255.0) / 255.0 * 255)) if a else 0,
                              int(round(b / (a / 255.0) / 255.0 * 255)) if a else 0,
                              int(round(a / n))))
        linhas.append(linha)
    return linhas

if __name__ == "__main__":
    destino = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icone.iconset")
    os.makedirs(destino, exist_ok=True)
    nomes = [(16, "icon_16x16.png"), (32, "icon_16x16@2x.png"),
             (32, "icon_32x32.png"), (64, "icon_32x32@2x.png"),
             (128, "icon_128x128.png"), (256, "icon_128x128@2x.png"),
             (256, "icon_256x256.png"), (512, "icon_256x256@2x.png"),
             (512, "icon_512x512.png"), (1024, "icon_512x512@2x.png")]
    feitos = {}
    for px, nome in nomes:
        if px not in feitos:
            ss = 4 if px <= 256 else 2
            feitos[px] = desenhar(px, ss)
            print("  desenhado %dpx" % px)
        escrever_png(os.path.join(destino, nome), px, px, feitos[px])
    print("  iconset pronto:", destino)
