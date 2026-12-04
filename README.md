# Diagnóstico Wi-Fi

App local que mede a rede Wi-Fi a que o computador estiver conectado **no
momento**, aponta o que está deixando lento e diz o que fazer — e, quando a
correção está do lado da máquina, faz.

Roda em **macOS** e em **Windows 10/11**. Um arquivo Python, só biblioteca
padrão, sem dependência para instalar.

> **Nenhum dado sai do computador.** Os testes de velocidade baixam arquivos
> públicos e, na medição de subida, enviam bytes zerados que o servidor
> descarta. O app não pede, não recebe e não guarda senha nenhuma — nem a do
> Wi-Fi, nem a do painel do roteador, nem a do usuário do sistema.

---

## O que ele mede

Sinal e relação sinal/ruído, canais ocupados pelos vizinhos, latência e jitter
até o roteador e até a internet, perda de pacotes, latência sob carga
(bufferbloat), download e upload em vários servidores, DNS, MTU do caminho,
IPv6, modelo do roteador e os primeiros saltos até a operadora.

Três modos: **Rápido** (~1 min), **Completo** (~4 min) e **Mapear a casa**, que
mede cômodo a cômodo e diz onde a cobertura cai.

## Corrigir pelo app

Cada achado traz embaixo o que fazer, e quando dá, um botão que faz. São quatro
tipos, e a diferença é quem executa:

| | Quem faz | Exemplos |
|---|---|---|
| **Botão azul** | O app, agora, sem senha | Trocar o DNS, limpar o cache, reconectar o rádio, ajustar o MTU |
| **Botão claro** | O app abre algo | Painel do roteador, ajustes de rede do sistema |
| **Comando** | Você cola num terminal com privilégio | O app monta a linha exata |
| **Passo a passo** | Você, no roteador | Trocar o canal, ligar o SQM |

**O app nunca entra no roteador.** Trocar o canal exige a senha do painel, e
ela é sua. Para isso ele abre a página certa, diz o valor exato e depois mede
de novo para confirmar que adiantou.

Desfazer devolve **o que estava antes**, não o padrão de fábrica: o valor
anterior fica anotado antes de qualquer mudança.

## Como rodar

**macOS** — monte o `.app` (veja [LEIA-ME.md](LEIA-ME.md)) ou rode direto:

```bash
python3 wifidoc.py
```

**Windows** — veja [`windows/LEIA-ME (Windows).txt`](windows/LEIA-ME%20(Windows).txt).

Pelo terminal, sem interface:

```bash
python3 wifidoc.py --cli           # laudo no terminal
python3 wifidoc.py --cli --full    # versão completa
python3 wifidoc.py --mapa          # mapeia a casa cômodo a cômodo
python3 wifidoc.py --monitor 180 --minutes 300
```

## Honestidade sobre o que ele não faz

- **Só mede de onde o computador está.** Para achar ponto morto da casa, é o
  modo *Mapear a casa* que serve.
- **A versão para Windows nunca rodou num Windows de verdade.** Foi escrita e
  revisada num Mac, com os leitores de cada comando testados contra saída real
  de `netsh`, `ping`, `arp` e `tracert` em três idiomas, e uma execução
  completa simulada do início ao fim. Simulação não é teste de campo. Se algum
  número sair estranho, `py -3 wifidoc.py --autoteste > saida.txt` existe
  exatamente para consertar o leitor sem adivinhação.
- **Velocidade tem piso, não teto.** O número é o melhor que ele conseguiu
  puxar, e pode ser menor que a capacidade real se os servidores de teste
  estiverem ruins naquele momento.
- **Uma medição é uma foto.** Para conclusão sobre horário de pico, use o modo
  monitor.
- **Comparar resolvedores de DNS numa rede instável tem limite.** Quando o
  trecho até o roteador varia mais que a diferença entre os resolvedores, não
  há medição que decida — e aí o app diz isso, em vez de eleger um vencedor.

## Arquivos

| | |
|---|---|
| `wifidoc.py` | O motor: sondas, veredito, correções e servidor local |
| `ui.html` | A interface |
| `LEIA-ME.md` | O manual completo da versão para Mac |
| `windows/` | Atalhos e manual da versão para Windows |
| `build/fazer_icone.py` | Gera o ícone do app |

As medições (`historico/`, `ultimo-laudo.json`, `mapa-da-casa.csv`) ficam fora
do repositório de propósito: carregam IP local, rota do provedor e nome de
cômodo de quem rodou o app.

## Licença

[MIT](LICENSE) — pode usar, copiar, modificar e distribuir, inclusive
comercialmente, mantendo o aviso de copyright. Sem garantia.
