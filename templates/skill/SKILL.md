---
# Nome da skill: igual ao nome da pasta, em minúsculas com hífens.
name: skill-exemplo
# Quando usar esta skill. O modelo lê esta frase para decidir se a carrega,
# por isso diga o que faz e em que situações.
description: Converte valores entre euros e outras moedas. Usar quando o pedido envolver câmbios ou valores noutra moeda.
metadata:
  # Ferramentas de tools.py que ficam disponíveis quando a skill é carregada.
  adk_additional_tools:
    - converter_moeda
  # Palavras-chave e exemplos: entram no Agent Card dos agentes que incluem
  # esta skill, e o registo A2A usa-os para os encontrar.
  tags:
    - câmbio
    - moeda
  examples:
    - Quanto são 100 dólares em euros?
---

# Conversão de moeda

Quando o utilizador pedir para converter um valor:

1. Identifique o valor, a moeda de origem e a de destino (códigos ISO, ex.: USD, EUR).
2. Use a ferramenta `converter_moeda`.
3. Responda com o valor convertido, arredondado a 2 casas decimais, e indique que
   as taxas são indicativas.

Se a moeda não for suportada, diga quais são as suportadas em vez de inventar uma taxa.

Material de apoio pode ir na pasta `references/` desta skill; o modelo pode
lê-lo quando precisar (ex.: `references/taxas.md`).
