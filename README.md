# Store Nova Vida Bot

Bot de gestão integrado ao Telegram com arquitetura **zero-cost** no Google Cloud Run (`min-instances=0`, `512Mi`, `southamerica-east1`) e persistência no Google Sheets.

## Visão Geral

- **Interface**: Telegram Webhook com navegação modular via `edit_message_text` e botão `❌ Cancelar` em todos os formulários.
- **Padronização**: cadastros, códigos, categorias, pagamentos e locações salvos em **CAIXA ALTA**.
- **Controle de acesso**: restrição de menus administrativos via `ADMIN_USER_IDS` (e compatibilidade com `ALLOWED_CHAT_ID`).
- **Performance**: reaproveitamento de conexão `gspread`, cache curto em memória (TTL padrão de `8.0s`, invalidado após gravações) e execução assíncrona via `asyncio.to_thread`.

## Módulos e Fluxos

- **💰 Caixa (Vendas / Compras)**
  - `➕ Nova Venda (Entrada)`: seleção por botão ou texto, sugestão de valor, forma de pagamento (`PIX`, `DINHEIRO`, `CARTÃO`), baixa de estoque e registro em `Movimentacoes`.
  - `➖ Compra / Despesa`: submenu com `➕ Adicionar` (descrição/fornecedor, valor e categoria `REPOSIÇÃO DE ESTOQUE` ou `DESPESA FIXA`) e `🧾 Prestação de contas`.
  - `💵 Saldo do Dia`: resumo diário em `America/Sao_Paulo`.

- **📦 Estoque**
  - `🔍 Consultar Produto`: submenu com `🔎 Por produto` (nome ou código) e `📋 Catálogo completo`.
  - `📥 Entrada de Mercadoria`: soma unidades ao saldo.
  - `➕ Cadastrar Produto`: registra produto com código, custos, venda e estoque inicial.

- **📚 Locação de Livros**
  - `➕ Cadastrar Livro`, `📖 Novo Empréstimo`, `🔄 Registrar Devolução` (com cálculo automático de multa por atraso) e `⏰ Livros Alugados / Atrasados`.
  - `📚 Ver Acervo / Ajustar`: listagem paginada dos livros cadastrados e ajuste de estoque (restrito a administradores).

- **📊 Relatórios de Atividades**
  - `📅 Resumo de Hoje`, `📆 Fechamento Mensal` e `📑 Exportar CSV / Excel` (`movimentacoes_store_nova_vida.csv`).

## Estrutura da Planilha (Google Sheets)

| Aba | Colunas | Finalidade |
| :--- | :--- | :--- |
| `Produtos` | `nome`, `preco_custo`, `preco_venda`, `estoque`, `codigo` | Catálogo de mercadorias e saldos |
| `Movimentacoes` | `data_hora`, `tipo`, `produto_nome`, `quantidade`, `valor_total`, `pagamento`, `categoria` | Livro-caixa de vendas, compras, taxas e multas |
| `Livros` | `codigo`, `titulo`, `autor`, `status`, `taxa_padrao`, `estoque` | Acervo de locação (`DISPONÍVEL` / `ALUGADO`) |
| `Locacoes` | `id_locacao`, `codigo_livro`, `titulo_livro`, `cliente`, `data_emprestimo`, `data_prevista`, `data_devolucao`, `taxa_cobrada`, `multa_cobrada` | Controle de empréstimos, devoluções e multas |

## Variáveis de Ambiente

Configure as variáveis diretamente no **Google Cloud Run** (ou em um arquivo `.env` local listado no `.gitignore`):

- `TELEGRAM_TOKEN`: token do bot gerado no `@BotFather`.
- `SPREADSHEET_ID`: ID da planilha do Google Sheets.
- `WEBHOOK_URL`: URL pública do serviço no Cloud Run.
- `WEBHOOK_SECRET`: segredo do webhook (opcional).
- `ADMIN_USER_IDS`: IDs numéricos dos administradores separados por vírgula.
- `ALLOWED_CHAT_ID`: fallback de ID autorizado (opcional).
- `SHEETS_CACHE_TTL`: TTL do cache em segundos (padrão `8.0`).
- `BOOK_LATE_FEE_PER_DAY`: multa diária por atraso na devolução (padrão `2.00`).

## Publicação (Git + Cloud Run)

1. **Git (local)** — na pasta do projeto:

```powershell
git add README.md database.py bot.py
git commit -m "docs: add sanitized README for Store Nova Vida Bot"
git push