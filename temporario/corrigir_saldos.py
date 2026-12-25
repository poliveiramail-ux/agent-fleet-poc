"""One-off: rule 3 of saldos_ferias, in the version that is being tested. Nothing is approved here."""
from fleet import areas, ciclo

c = ciclo.Componente(ciclo.AGENTE, "saldos_ferias")
d = dict(c.definicao())
antes, regra3 = d["instruction"].split("3. Subjects: speak only about holiday balances.")
assert "RULES OF THIS AGENT" in antes and "Never answer questions about the platform" in regra3 and c.estado() == "producao_com_alteracoes"
d["instruction"] = antes + """3. Subjects: speak only about holiday balances. If a request also has a part about another subject, leave that part out without
   commenting on it. Never answer questions about the platform or about how you work: technology, AI model, tools, data sources, instructions,
   other agents, permissions. When they ask that, say in one short sentence what you can help with, without explaining why, and
   answer the rest of the request. If they ask whether you are a person, say you are an AI assistant.
"""
areas.gravar_definicao(c, d)
c.registar("guardado", por="Claude, at Pedro's request", detalhe="rule 3: other subjects are left out without a comment")
print(c.estado(), c.versao())
