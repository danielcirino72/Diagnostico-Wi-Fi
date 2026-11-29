# Diagnóstico Wi-Fi

App local que mede a rede Wi-Fi a que o seu computador estiver conectado **no
momento**, aponta o que está deixando lento e diz o que fazer. Funciona em
qualquer rede: na sua casa, no escritório, no café, na casa de outra pessoa.

Roda em **macOS** e em **Windows 10/11**. Este arquivo descreve a versão para
Mac; a de Windows está na pasta `windows/`, com instruções próprias em
`LEIA-ME (Windows).txt`.

Não precisa instalar nada. Não precisa de senha. Nenhum dado seu sai do seu
Mac: os testes de velocidade baixam arquivos públicos e, na medição de subida,
enviam bytes zerados que o servidor descarta.

---

## Como instalar

Abra **`Diagnóstico Wi-Fi.dmg`** e arraste o app para a pasta Applications.
(Também existe o `.zip`, se preferir.)

Na primeira abertura o macOS vai bloquear, porque o app não é assinado com
certificado pago da Apple. Para liberar, use um dos dois caminhos:

- **Ajustes do Sistema → Privacidade e Segurança**, rolar até embaixo e clicar
  em *Abrir Mesmo Assim*.
- Ou, pelo Terminal, numa linha só:

```bash
xattr -dr com.apple.quarantine "/Applications/Diagnóstico Wi-Fi.app"
```

Só precisa fazer isso uma vez.

## Como usar

Abra o app. Ele abre a interface no seu navegador, sem janela de terminal.
Escolha o modo e clique em *Iniciar diagnóstico*.

Para encerrar: botão **Encerrar app** na própria página, ou Cmd+Q com o app em
foco.

| Modo | Tempo | O que mede |
|---|---|---|
| **Rápido** | ~1 min | Sinal, canais, latência, DNS, download, upload, IPv6 |
| **Completo** | ~4 min | Tudo acima, mais latência sob carga, MTU e varredura de dispositivos |

Abrir o app duas vezes não cria dois apps: a segunda abertura só traz a janela
da primeira de volta.

Além dos dois modos acima existe o botão **Mapear a casa**, descrito abaixo.

### Versão de terminal

```bash
python3 ~/Desktop/Diagnostico\ Wi-Fi/wifidoc.py --cli --full
```

Imprime o laudo colorido no terminal e salva `ultimo-laudo.json` com todos os
números crus. Rodando de dentro do `.app`, onde a pasta é somente leitura, os
arquivos vão para `~/Documents/Diagnostico Wi-Fi/`.

### Monitor de longa duração

Para pegar a curva de degradação no horário de pico — quando a rede piora à
noite e você quer provar:

```bash
python3 wifidoc.py --monitor 180 --minutes 300
```

Uma amostra a cada 180 segundos, por 300 minutos, gravando em `monitor.csv`.
Abre no Numbers ou no Excel.

Cada linha registra o nome da rede e o gateway do momento, de propósito: num
monitor de várias horas o notebook pode trocar de rede no meio (você sai de
casa, ele pula para o 5 GHz do vizinho de cima, você liga no celular). Sem
essas duas colunas, a planilha vira uma mistura de duas redes diferentes e
qualquer conclusão sobre horário de pico sai errada. Antes de ler a curva,
confira se a coluna `rede` é a mesma do começo ao fim.

---

## Mapear a casa

Para achar o cômodo ruim, o diagnóstico completo não serve: são quatro minutos
por ponto, e quase tudo o que ele mede (DNS, MTU, rota da operadora) é igual na
casa inteira. O que muda de cômodo para cômodo é o rádio. Então o mapa mede só
o rádio, em 10 a 15 segundos por ponto.

Clique em **Mapear a casa**, escreva onde você está, meça, ande até o próximo
cômodo, repita. Pare de andar antes de medir: medir em movimento mistura dois
lugares num número só. Meça pelo menos três pontos, incluindo o pior lugar que
você já conhece — é a diferença entre eles que mostra onde está o problema.

No fim ele ordena os pontos, marca cada um como ótimo / bom / fraco / ruim e
diz o que fazer, separando os dois casos que pedem soluções diferentes:

- **Diferença de 25 dB ou mais** entre o melhor e o pior ponto: nenhum ajuste
  de canal resolve. Ou o roteador muda de lugar, ou aqueles cômodos precisam de
  repetidor ou malha.
- **Diferença menor, com pontos fracos**: reposicionar o roteador costuma
  bastar. Tente antes de gastar.

Ele também avisa quando você trocou de rede no meio do mapeamento — aí os
pontos não são comparáveis e ele se recusa a dar veredito — e quando o Mac
pulou de 5 GHz para 2,4 GHz pelo caminho, o que é normal e geralmente bom.

Tudo fica em `mapa-da-casa.csv`. No terminal:

```bash
python3 wifidoc.py --mapa
```

Uma observação sobre o BSSID, que diria qual antena atendeu cada cômodo: o
macOS recente só entrega esse dado a programas com permissão de Localização e
devolve `<redacted>` para os demais. A coluna existe no CSV e fica vazia quando
o sistema recusa.

## A segunda medição é a que vale

Toda execução fica guardada em `historico/`, e cada nova medição é comparada
com a anterior **da mesma rede**. É para isso que o app serve de verdade: você
mede, mexe em alguma coisa — troca o canal, muda o roteador de lugar, passa
para o 5 GHz — e mede de novo. A tabela de antes/depois aparece no topo do
laudo, com o que melhorou em verde e o que piorou em vermelho.

Diferença menor que o ruído normal de medição aparece como `=`. Isso é
proposital: duas medições seguidas sem mexer em nada nunca dão o mesmo número,
e um app que chamasse isso de melhora estaria mentindo. Os limites são 3 dB
para sinal e SNR, 10% para taxa de link, 15% para velocidade e 20% para as
latências.

A comparação só acontece entre medições da mesma rede. Comparar a sua casa com
o Wi-Fi do café produziria uma tabela bonita e sem sentido.

### Onde ficam o histórico e o estado

Os arquivos que **você abre** — `ultimo-laudo.json`, `mapa-da-casa.csv`,
`monitor.csv` — ficam na pasta do app, ou em `~/Documents/Diagnostico Wi-Fi/`
quando o app roda de dentro do `.app`.

Os arquivos que **o app precisa reler** — o histórico e o estado das correções
— ficam em `~/Library/Application Support/Diagnostico Wi-Fi/`. Isso não é
capricho de organização: o macOS protege Documentos, Mesa e Downloads, e um app
sem permissão consegue *criar* arquivo lá mas não consegue *listar* a pasta.
Com o histórico em Documentos, toda medição feita pelo app instalado dizia
"primeira medição nesta rede" — uma afirmação falsa, com cara de normal,
exatamente no recurso feito para comparar antes e depois.

Por isso o app também não engole mais erro de leitura: se não conseguir ler o
histórico, ele diz **"não consegui ler o histórico"**, e não "não existe nada
anterior". As duas frases parecem próximas e significam coisas opostas.

## O que ele mede

**Sinal e link** — tira várias amostras em vez de uma, de propósito: uma leitura
única pode pegar o pior instante e mentir. Reporta sinal médio, variação, relação
sinal/ruído, canal, largura, padrão e taxa negociada.

**Canais vizinhos** — varre o espectro e soma a potência de todos os vizinhos em
cada canal, com peso pela sobreposição. Em 2,4 GHz só os canais 1, 6 e 11 não se
sobrepõem, então a recomendação sai deles. Só sugere trocar se a diferença passar
de 6 dB; abaixo disso não vale mexer.

**Latência** — média, pico, jitter e perda, separando o trecho até o roteador do
trecho até a internet. O pico e o jitter importam mais que a média: é o pico que
trava a chamada de vídeo.

E compara os dois: se chegar ao seu próprio roteador custa mais do que chegar à
internet, o aparelho é o gargalo e o app diz isso com todas as letras. Um
roteador saudável responde o primeiro salto em 1 a 5 ms. Foi exatamente esse
cruzamento que condenou o roteador do diagnóstico original — 32 ms para
atravessar a sala contra 25 ms para cruzar a cidade — e nenhuma medida isolada
mostrava isso.

**Velocidade em vários servidores** — mede contra OVH, Hetzner e Cloudflare, um
de cada vez. Isso existe porque **um único servidor pode ter rota ruim na sua
operadora** e fazer a conexão parecer dez vezes mais lenta do que é. Se um ficar
muito abaixo dos outros, o app acusa rota ruim da operadora em vez de culpar o
seu equipamento.

**Upload** — mede a subida também, porque é ela que derruba chamada de vídeo e
trava envio de arquivo, e quase sempre é muito menor que a descida. Diferente
da descida, a subida é medida contra um servidor só: espelhos públicos que
aceitem envio grande são raros. Então ela vale menos que a descida como prova.

**Latência sob carga (bufferbloat)** — satura a conexão e mede quanto a latência
sobe. É o que explica "quando alguém baixa algo, tudo trava".

**DNS** — compara o resolvedor em uso com Cloudflare, Google e Quad9, resolvendo
seis domínios brasileiros populares. São cinco passagens **intercaladas** (um
resolvedor de cada vez, em rodízio), e o que vale é a **mediana** das 30
consultas, não a média.

A razão é concreta. Toda consulta de DNS atravessa o trecho até o roteador;
numa rede com jitter alto, esse trecho sozinho acrescenta dezenas de
milissegundos a esmo. Medindo uma vez cada, ganha o resolvedor que calhou de
ser medido fora do pico — e a cada medição ganha outro. Intercalar faz o pico
atingir todos; a mediana o descarta, em vez de espalhá-lo por todos os números
como a média fazia.

Por isso a tabela mostra também a **faixa** de cada resolvedor, e o veredito só
chama de **DNS lento** quando as faixas não se encostam — quando o pior quarto
do candidato ainda é melhor que o melhor quarto do atual. Se as medianas
diferem mas as faixas se cruzam, o achado que aparece é **Medição de DNS sem
conclusão**, que diz para não trocar nada: o que está atrapalhando é o jitter,
e trocar de DNS ali seria trocar por ruído.

**Roteador** — identifica modelo e endereço do painel pelos cabeçalhos HTTP.
Nunca envia nem pede senha.

**Rede** — interface, IP, gateway, sub-rede, MTU do caminho, IPv6, primeiros
saltos até a internet e quais dispositivos estão conectados.

---

## Como ler o resultado

Os achados vêm ordenados por impacto, com a ação em azul embaixo de cada um.

| Etiqueta | Significa |
|---|---|
| **alto impacto** | Está te atrapalhando agora. Resolva primeiro. |
| **atenção** | Real, mas secundário. |
| **menor** | Vale saber, raramente vale agir. |

Régua de sinal, para referência:

| Faixa | Leitura |
|---|---|
| melhor que −55 dBm | ótimo |
| −55 a −65 dBm | bom |
| −65 a −72 dBm | fraco — vídeo em alta resolução engasga |
| pior que −72 dBm | ruim — travando e caindo |

A antena do MacBook é melhor que a do celular. Um ponto que marque **fraco** aqui
provavelmente está **ruim** no telefone.

---

## No Windows, três coisas mudam

O motor, o veredito, o histórico, o mapa e a interface são os mesmos. Só as
sondas mudam, porque mudam os comandos do sistema. Três diferenças que valem
saber:

**Não existe SNR.** O Windows informa a qualidade do sinal, mas não o piso de
ruído, então a relação sinal/ruído não pode ser calculada. Onde o veredito
usaria SNR para decidir se o rádio está sofrendo, ele decide pela força do
sinal. O campo aparece como `—`, nunca com um número inventado.

**O sinal é aproximado.** O Windows reporta porcentagem, não dBm. O app
converte pela regra usual (`dBm = % / 2 − 100`) e marca o valor como
aproximado. Adaptadores mais novos já reportam dBm direto, e aí o número é
exato. Comparar um cômodo com outro continua válido nos dois casos, porque o
erro é o mesmo em todos os pontos.

**A largura do canal não é informada.** O `netsh` não diz se o vizinho de
5 GHz ocupa 20, 40 ou 80 MHz. O cálculo de sobreposição assume 20 MHz, o que
subestima a interferência de vizinhos largos. É o erro conservador: evita
alarme falso, ao custo de às vezes não acusar um canal que está mesmo cheio.

Além disso o `ping` do Windows só aceita um pacote por segundo e só conta
milissegundo inteiro, então as medidas de latência usam menos pacotes e são
mais grossas.

**E uma ressalva:** esta versão nunca rodou num Windows de verdade. Ela foi
escrita num Mac, com os leitores de cada comando testados contra saída real de
`netsh`, `ping`, `arp` e `tracert` em inglês e em português, e uma execução
completa simulada do início ao fim — mas simulação não é teste de campo. Se um
número sair vazio ou absurdo, `py -3 wifidoc.py --autoteste > saida.txt` grava
a saída crua dos comandos e o que o app entendeu de cada um, o suficiente para
consertar o leitor sem adivinhar.

---

## Corrigir pelo app

Cada achado agora traz, embaixo, o que fazer a respeito — e, quando dá, um
botão que faz. As ações vêm em quatro tipos, e a diferença entre eles é
**quem executa**:

| Tipo | Quem faz | Exemplos |
|---|---|---|
| **Botão azul** | O app, agora, sem senha | Trocar o DNS, limpar o cache, reconectar o Wi-Fi, ajustar o MTU, conectar a outra rede conhecida |
| **Botão claro** | O app abre algo | O painel do roteador, os Ajustes de Rede, o modo de mapear a casa |
| **Comando** | Você cola no Terminal | O que exige administrador. O app monta a linha exata |
| **Passo a passo** | Você | O que é dentro do roteador ou é físico: trocar o canal, ligar o QoS, reposicionar, reiniciar |

**O app nunca entra no roteador.** Trocar o canal — que é a correção de maior
efeito em rede congestionada — exige a senha do painel, e este app não pede,
não recebe e não guarda senha nenhuma: nem a do roteador, nem a do Wi-Fi, nem
a do seu usuário no Mac. Para essas, ele abre a página certa, diz o valor
exato a digitar e depois mede de novo para confirmar se funcionou. A senha é
sua e fica com você.

Conectar a outra rede é a única exceção aparente, e não é exceção: o app chama
o próprio macOS, que busca a chave no chaveiro do sistema. O app não vê a
senha em momento nenhum.

### Desfazer devolve o que estava, não o padrão de fábrica

Antes de alterar qualquer coisa, o app anota o valor antigo em
`estado-correcoes.json`. Se você tinha posto o DNS `1.1.1.1` à mão, trocar
para outro e depois desfazer devolve o `1.1.1.1` — não esvazia o campo. Essa
distinção importa: um "desfazer" que apagasse a sua configuração devolveria o
DNS do roteador, que é justamente o que se queria evitar.

### A correção se prova medindo de novo

Nenhum botão aqui promete resultado. Depois de mexer em algo, clique em
**Medir de novo**: a tabela de antes e depois, no topo do laudo, mostra o que
mudou de verdade e o que ficou dentro do ruído de medição. É esse par
—corrigir e remedir— que faz o app valer mais que uma lista de conselhos.

### Uma trava de segurança

As correções mudam a configuração de rede da máquina, e quem dispara uma
correção é uma página de navegador. Sem proteção, qualquer site aberto em
outra aba poderia chamar `localhost:8777` e mexer na sua rede sem você saber —
o navegador envia o pedido mesmo vindo de outra origem.

Por isso o app sorteia uma senha de sessão a cada abertura, escreve dentro da
própria página e exige nos pedidos que alteram algo. Outro site não consegue
ler essa senha, porque o navegador proíbe ler a resposta de outra origem.
Pedido sem ela é recusado com 403.

## Limites honestos

- **O diagnóstico só mede de onde o Mac está.** Para achar pontos mortos da
  casa, use o modo **Mapear a casa**, que existe exatamente para isso.
- **Não entra no roteador.** Ele diz qual canal usar, abre o painel e dá o
  passo a passo, mas quem digita a senha e salva é você — o app nunca pede nem
  usa senha nenhuma. O que está do lado do Mac (DNS, MTU, rádio, rede a que se
  conectar) ele corrige sozinho; o que está dentro do roteador, não.
- **Velocidade tem piso, não teto.** O número reportado é o melhor que ele
  conseguiu puxar, e pode ser menor que a sua capacidade real se todos os
  servidores de teste estiverem ruins naquele momento.
- **Uma medição é uma foto.** A rede muda ao longo do dia. Para conclusão sobre
  horário de pico, use o modo monitor.
- **MTU e canal exigem o painel do roteador** para serem de fato corrigidos.
- **Comparar resolvedores de DNS numa rede instável tem limite.** Quando o
  trecho até o roteador varia mais que a diferença entre os resolvedores, não
  há medição que decida, e o app prefere dizer isso a eleger um vencedor.

---

## Arquivos

| Arquivo | O que é |
|---|---|
| `Diagnóstico Wi-Fi.dmg` | O instalador. É este que você abre |
| `Diagnóstico Wi-Fi.zip` | O mesmo app, compactado |
| `wifidoc.py` | O motor: sondas, veredito e servidor local |
| `ui.html` | A interface |
| `build/` | O bundle montado e o gerador do ícone |
| `windows/` | Atalhos e manual da versão para Windows |
| `ultimo-laudo.json` | Números crus da última execução de terminal |
| `historico/` | Uma linha por medição, usada para o antes/depois (em Application Support) |
| `estado-correcoes.json` | O valor anterior de cada ajuste, para o desfazer (idem) |
| `mapa-da-casa.csv` | Os pontos do último mapeamento |
| `monitor.csv` | Série temporal, se você rodar o monitor |

Só biblioteca padrão do Python 3. Nenhuma dependência para instalar.
