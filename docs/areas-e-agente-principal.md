# Áreas e agente principal

Documento de arquitetura completo: "Arquitetura: agentes por área" (Claude Doc do projeto).
Este guia resume o que já está implementado.

## Regras

- **Cada área tem um agente principal.** As áreas são as da Sheet de aprovadores
  (separador `Areas`). O principal chama-se `principal_<área>` (ex.:
  `principal_ferias_e_ausencias`), é o ponto de entrada da área e o único agente dela
  que se encontra de fora. Encaminha e orquestra; não resolve casos.
- **É criado sozinho.** Quando o criador grava o primeiro agente de uma área, a
  plataforma cria o principal a partir do modelo em `fleet/areas.py`, com as perguntas
  de teste desse agente (o principal tem de as encaminhar). Agentes antigos que já têm
  área ganham o principal na sincronização seguinte do portal.
- **Testados e aprovados juntos.** O principal não pode ser aprovado sozinho. Aprovar o
  primeiro especialista aprova os dois, e para isso as perguntas de teste dos dois têm de
  estar certas. Depois de o principal estar em produção, cada especialista novo é
  aprovado sozinho.
- **Visibilidade.** No cartão A2A (e no Agent Registry), o principal leva a etiqueta
  `fleet-principal` e as capacidades de todos os especialistas da área; cada
  especialista leva `fleet-interno`. As ferramentas `find_agents` e `call_agent` só
  mostram e deixam chamar especialistas da mesma área; de outras áreas, só principais.
  Agentes sem área continuam visíveis para todos.
- **Área que não existe = rascunho.** Se a área não está na Sheet de aprovadores (ou não
  tem aprovador), o agente é gravado em **rascunho**: corre na sandbox para ser
  experimentado, mas não pode ser aprovado. Fica um pendente `area_em_falta` no
  separador `Pendentes` da Sheet de aprovadores (ou em `pendentes.csv`, se a Sheet não
  estiver acessível), que os administradores da plataforma veem. Não há aprovador por
  omissão. Quando um administrador acrescenta a área, o agente volta a teste e ganha o
  principal na sincronização seguinte.

## Onde está no código

| Ficheiro | O quê |
|---|---|
| `fleet/areas.py` | modelo do principal, criação, `manter()` (rascunhos e principais em falta) |
| `fleet/ciclo.py` | estado `rascunho`, pendências, aprovação conjunta |
| `fleet/agent_card.py` | etiquetas `fleet-principal` e `fleet-interno` |
| `fleet/a2a_tools.py` | `visivel()`: filtro de `find_agents` e `call_agent` |
| `fleet/builder.py` | ferramenta `especialistas_da_area` do principal |
| `fleet/pendentes.py` | separador `Pendentes` da Sheet de aprovadores |

## Limites do protótipo

A visibilidade é garantida pelas nossas ferramentas, não por permissões IAM: quem souber
o endereço de um especialista consegue chamá-lo diretamente (por exemplo com
`fleet chamar`, que é uma ferramenta de administração).
