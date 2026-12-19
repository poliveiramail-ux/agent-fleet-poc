# Como criar uma skill

Uma skill é uma capacidade reutilizável (instruções + ferramentas) que qualquer
agente pode incluir. Não tem endereço próprio: corre dentro do agente que a usa.
Segue a norma aberta Agent Skills (`SKILL.md`), que o Google ADK suporta de raiz.

```
skills/<nome>/
  SKILL.md     descrição + instruções
  tools.py     ferramentas Python (opcional)
  references/  documentos de apoio que o modelo pode ler (opcional)
```

## 1. Criar a pasta a partir do template

```bash
python -m fleet.new skill converter-moeda
```

Cria `skills/converter-moeda/`. O nome é em minúsculas com hífens e tem de ser
igual ao nome da pasta.

## 2. Editar `SKILL.md`

O topo do ficheiro (entre `---`) é a ficha da skill:

```yaml
---
name: converter-moeda
description: Converte valores entre euros e outras moedas. Usar quando o pedido envolver câmbios.
metadata:
  adk_additional_tools:      # funções de tools.py que a skill disponibiliza
    - converter_moeda
  tags: [câmbio, moeda]      # vão para o Agent Card de quem a incluir
  examples:
    - Quanto são 100 dólares em euros?
---
```

- **description** é o que o modelo lê para decidir se carrega a skill: diga o que
  faz e quando usar.
- **tags** e **examples** entram no Agent Card dos agentes que incluem a skill, e o
  registo A2A usa-os nas pesquisas. Uma skill nova torna, assim, o agente
  encontrável por essas capacidades.

Abaixo da ficha ficam as instruções, em Markdown: os passos que o modelo deve seguir
quando usa a skill.

## 3. Escrever as ferramentas (`tools.py`)

Funções Python com type hints e docstring, uma por cada nome em
`adk_additional_tools`. Os nomes têm de ser únicos dentro de um agente (prefira
`converter_moeda` a `converter`). Para registar um passo do processo, use
`log_event(tool_context, "evento", "detalhe")`, como nos agentes.

## 4. Incluir a skill num agente

No `agent.yaml` do agente:

```yaml
skills:
  - converter-moeda
```

O agente procura a skill primeiro em `agents/<agente>/skills/` e depois em
`skills/` na raiz do repositório (e em `FLEET_SKILLS_PATH`, se definido). Uma skill
só usada por um agente pode viver dentro da pasta dele; uma skill partilhada vai
para `skills/`.

## Como o agente usa a skill

O ADK mostra ao modelo só o nome e a descrição de cada skill. Quando um pedido
precisa dela, o modelo chama `load_skill`, recebe as instruções do `SKILL.md`, e
só então as ferramentas da skill passam a estar disponíveis. Assim, um agente pode
incluir muitas skills sem encher o contexto do modelo.

## Testar

`pytest` na raiz corre os testes da plataforma; `tests/test_skills.py` mostra como
testar uma skill com um modelo falso, sem gastar chamadas ao modelo real.
