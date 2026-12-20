# Clipping FECAP por coleta pública agendada

Rota aprovada em 20/12/2026, sem chave Knewin e sem administrador
Microsoft 365. Não substitui a cobertura do Knewin nem escreve no arquivo
operacional da FECAP.

## Fluxo

```text
GDELT DOC 2.0 (fallback público já existente, janela móvel de 7 dias)
  -> classificação include / review / exclude (src/clipping.py)
  -> deduplicação por URL canônica
  -> append idempotente nas abas mensais da cópia local
  -> fila de revisão humana na aba Revisao da cópia local
  -> releitura do arquivo gravado
  -> replay: zero appends e bytes idênticos
  -> evidência JSON com contagens e hashes
```

## Comando

```bash
python scripts/run_public_clipping.py --once --days 7 \
  --workbook-copy data/private/Clipping_2026-copia-local.xlsx
```

- A cópia é criada vazia no contrato de 9 colunas se não existir; se já
  existir (ex.: cópia autorizada do histórico), é atualizada no lugar,
  preservando abas, registros e hyperlinks pelo append existente.
- O nome operacional exato `Clipping_2026.xlsx` é recusado: a automação
  só escreve em cópia local.
- Itens `review` (referência real sem contexto suficiente, ou
  enriquecimento incompleto) ficam na aba `Revisao` para aprovação humana;
  nada duvidoso entra nas abas mensais.
- A janela de 7 dias se sobrepõe entre execuções diárias de propósito:
  a deduplicação por URL canônica e por chave de idempotência absorve a
  sobreposição sem duplicar.

## Agendamento proposto

`docs/public-clipping-schedule.yml.template`: segunda a sexta às 08:00
(America/Sao_Paulo), sem segredos, `contents: read`, concorrência única.
A cópia persiste entre execuções via cache do Actions e é publicada como
artefato (retenção de 30 dias) junto com a evidência de cada execução.
Se o cache for perdido, a cópia é recriada e a janela de 7 dias recolecta
o período recente; o histórico anterior à janela não é reconstruído por
esta rota.

## Ativação (após merge autorizado)

1. Copiar o template para `.github/workflows/public-clipping.yml` na main
   pela interface web do GitHub.
2. Disparar uma vez manualmente (`workflow_dispatch`) e conferir o
   artefato: cópia atualizada, evidência `PASS`, `replay_appended: 0` e
   `replay_byte_identical: true`.
3. O agendamento passa a valer a partir da main; execuções seguintes só
   anexam itens novos.

## Limites declarados

- Cobertura pública menor que a do Knewin; homônimos e contexto fraco
  caem em revisão ou exclusão, nunca em publicação automática duvidosa.
- O arquivo operacional e o painel Power BI continuam fora desta rota;
  a conciliação Excel × Power BI segue pendente de prova própria.
