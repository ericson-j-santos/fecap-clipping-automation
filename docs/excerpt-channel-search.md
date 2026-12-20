# Descoberta de canais por trechos do Word

Automatiza a etapa manual da rotina de clipping: pegar trechos do texto
em Word da notícia e pesquisar cada trecho para descobrir em quais
canais de comunicação ela pode ter sido publicada.

## Fluxo

```text
documento Word (.docx) ou texto (.txt/.md) da notícia
  -> leitura com a biblioteca padrão (sem dependência nova)
  -> extração de trechos representativos e distintivos do próprio texto
     (nomes próprios, números e termos específicos; rodapé e navegação fora)
  -> pesquisa de cada trecho como frase exata na fonte pública já
     existente (GDELT DOC 2.0, src/gdelt_api.py), sem chave
  -> agrupamento por canal (domínio), deduplicado por URL canônica
  -> releitura da página encontrada: confirmed só se as palavras do
     trecho estiverem nela; sem conferência, candidate para revisão
  -> evidência JSON com trecho, consulta, canal, título, link e estado
```

## Comando

```bash
python scripts/search_excerpt_channels.py \
  --input data/private/noticia.docx --days 180
```

- `--max-excerpts` controla quantos trechos são pesquisados (padrão 5).
- `--no-verify` pula a releitura das páginas; tudo fica `candidate`.
- A evidência vai para `evidence/private/excerpt-channel-search.json`
  (ou `--evidence`), com o resumo impresso no terminal: canais
  confirmados primeiro, depois candidatos, sempre com link.

## O que precisa ser fornecido

O arquivo Word (ou texto) com o conteúdo completo da notícia. Nada
mais: sem chave, sem acesso a planilha e sem escrita em arquivo algum
além da evidência JSON.

## Limites declarados

- Canal só aparece se a fonte pública retornou a matéria; nada é
  inventado a partir do texto.
- `candidate` significa "a fonte retornou, mas o trecho não foi
  conferido na página" — vai para revisão humana, não é publicação
  comprovada.
- Trecho sem retorno (`not_found`) não prova que a notícia não foi
  publicada: a cobertura pública é menor que a do serviço contratado,
  e canais fora do índice público não aparecem.
- Se a fonte pública falhar em todos os trechos, a execução falha
  fechada em vez de concluir "nenhum canal".
- Esta etapa só descobre e registra canais com evidência; ela não
  escreve na cópia local nem no arquivo operacional. Alimentar o
  clipping com os canais confirmados é decisão separada.
