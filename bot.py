import asyncio
import io
import logging
import math
import os
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import database as db
from database import (
    add_livro,
    add_produto,
    consultar_estoque,
    entrada_mercadoria,
    exportar_movimentacoes_csv,
    fechamento_mensal,
    init_db,
    listar_livros,
    listar_locacoes_ativas,
    listar_produtos_resumo,
    obter_locacoes_abertas,
    prestacao_contas_saidas,
    registrar_devolucao,
    registrar_emprestimo,
    registrar_movimentacao,
    resumo_hoje,
    saldo_do_dia,
)

try:
    from database import resumo_patrimonial as _db_resumo_patrimonial
except ImportError:
    _db_resumo_patrimonial = None

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("store-nova-vida")


def _parse_ids() -> set[str]:
    bruto = f"{os.getenv('ADMIN_USER_IDS', '')},{os.getenv('ALLOWED_CHAT_ID', '')}"
    return {item.strip() for item in bruto.split(",") if item.strip()}


ADMIN_IDS = _parse_ids()
LIVROS_POR_PAGINA = 8

(
    VENDA_PROD, VENDA_QTD, VENDA_VALOR, VENDA_PAG, VENDA_CONF,
    COMPRA_DESC, COMPRA_VALOR, COMPRA_CAT, COMPRA_CONF,
    EST_CONSULTA, EST_ENT_PROD, EST_ENT_QTD,
    ADD_NOME, ADD_CUSTO, ADD_VENDA, ADD_EST,
    LIV_ADD_TITULO, LIV_ADD_AUTOR, LIV_ADD_TAXA, LIV_ADD_ORIGEM, LIV_ADD_PATRIMONIO, LIV_ADD_COD,
    LIV_AJ_COD, LIV_AJ_QTD,
    EMP_LIVRO, EMP_CLIENTE, EMP_DIAS, EMP_TAXA, EMP_MOMENTO_PAG, EMP_PAG,
    DEV_LIVRO, DEV_PAG,
) = range(32)


def is_admin(update: Update) -> bool:
    if not ADMIN_IDS:
        return True
    user = update.effective_user
    chat = update.effective_chat
    candidatos = {str(x) for x in (user.id if user else None, chat.id if chat else None) if x is not None}
    return bool(candidatos & ADMIN_IDS)


def btn_cancelar() -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton("❌ Cancelar", callback_data="flow_cancel")]


def pagamento_kb(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("PIX", callback_data=f"{prefix}:PIX"),
            InlineKeyboardButton("DINHEIRO", callback_data=f"{prefix}:DINHEIRO"),
            InlineKeyboardButton("CARTÃO", callback_data=f"{prefix}:CARTÃO"),
        ],
        btn_cancelar(),
    ])


def menu_principal_kb(admin: bool) -> InlineKeyboardMarkup:
    if admin:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("💰 Caixa (Vendas / Compras)", callback_data="mod_caixa")],
            [
                InlineKeyboardButton("📦 Estoque", callback_data="mod_estoque"),
                InlineKeyboardButton("📚 Locação de Livros", callback_data="mod_livros"),
            ],
            [InlineKeyboardButton("📊 Relatórios de Atividades", callback_data="mod_rel")],
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📚 Locação de Livros", callback_data="mod_livros")],
        [InlineKeyboardButton("🔍 Consultar Produto", callback_data="mod_consulta_prod")],
    ])


def menu_caixa_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 ➕ Nova Venda (Entrada)", callback_data="cx_venda")],
        [InlineKeyboardButton("➖ Compra / Despesa", callback_data="mod_compra_despesa")],
        [InlineKeyboardButton("💵 Saldo do Dia", callback_data="cx_saldo")],
        [InlineKeyboardButton("⬅️ Voltar", callback_data="menu_home")],
    ])


def menu_compra_despesa_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Adicionar", callback_data="cx_compra")],
        [InlineKeyboardButton("🧾 Prestação de contas", callback_data="cx_prestacao")],
        [InlineKeyboardButton("⬅️ Voltar", callback_data="mod_caixa")],
    ])


def menu_estoque_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 Consultar Produto", callback_data="mod_consulta_prod")],
        [InlineKeyboardButton("📥 Entrada de Mercadoria", callback_data="est_entrada")],
        [InlineKeyboardButton("➕ Cadastrar Produto", callback_data="est_add")],
        [InlineKeyboardButton("⬅️ Voltar", callback_data="menu_home")],
    ])


def submenu_consulta_produto_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔎 Por produto", callback_data="est_consulta")],
        [InlineKeyboardButton("📋 Catálogo completo", callback_data="est_catalogo")],
        [InlineKeyboardButton("⬅️ Voltar", callback_data="mod_estoque")],
    ])


def menu_livros_kb(admin: bool) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("📚 Ver Acervo / Ajustar", callback_data="lv_acervo:0")],
        [InlineKeyboardButton("➕ Cadastrar Livro", callback_data="lv_add")],
        [InlineKeyboardButton("📖 Novo Empréstimo", callback_data="lv_emp")],
        [InlineKeyboardButton("🔄 Registrar Devolução", callback_data="lv_dev")],
        [InlineKeyboardButton("⏰ Livros Alugados / Atrasados", callback_data="lv_lista")],
    ]
    if admin:
        rows.append([InlineKeyboardButton("✏️ Ajustar Estoque de Livro", callback_data="lv_ajustar")])
        rows.append([InlineKeyboardButton("⬅️ Voltar", callback_data="menu_home")])
    return InlineKeyboardMarkup(rows)


def menu_relatorios_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📅 Resumo de Hoje", callback_data="rel_hoje")],
        [InlineKeyboardButton("📆 Fechamento Mensal", callback_data="rel_mes")],
        [InlineKeyboardButton("📈 Resumo Patrimonial", callback_data="rel_patrimonio")],
        [InlineKeyboardButton("📑 Exportar CSV / Excel", callback_data="rel_csv")],
        [InlineKeyboardButton("⬅️ Voltar", callback_data="menu_home")],
    ])


async def render_view(update: Update, texto: str, kb: InlineKeyboardMarkup | None = None):
    if update.callback_query:
        q = update.callback_query
        try:
            await q.edit_message_text(text=texto, reply_markup=kb)
            return
        except BadRequest as exc:
            if "Message is not modified" in str(exc):
                return
        await q.message.reply_text(text=texto, reply_markup=kb)
    elif update.message:
        await update.message.reply_text(text=texto, reply_markup=kb)


async def send_long_text(update: Update, texto: str, kb: InlineKeyboardMarkup | None = None):
    msg_target = update.callback_query.message if update.callback_query else update.message
    if not msg_target:
        return
    limite = 4000
    if len(texto) <= limite:
        await msg_target.reply_text(text=texto, reply_markup=kb)
        return
    for i in range(0, len(texto), limite):
        parte = texto[i:i + limite]
        eh_ultima = (i + limite) >= len(texto)
        await msg_target.reply_text(text=parte, reply_markup=kb if eh_ultima else None)


def _formatar_acervo_livros(livros: list[dict], pagina: int) -> tuple[str, InlineKeyboardMarkup]:
    total = len(livros)
    total_paginas = max(1, math.ceil(total / LIVROS_POR_PAGINA))
    pagina = max(0, min(pagina, total_paginas - 1))
    lote = livros[pagina * LIVROS_POR_PAGINA : (pagina + 1) * LIVROS_POR_PAGINA]

    linhas = [f"📚 ACERVO CADASTRADO ({total} livros) — PÁG. {pagina + 1}/{total_paginas}\n"]
    for i, l in enumerate(lote, start=pagina * LIVROS_POR_PAGINA + 1):
        cod = l.get("codigo") or f"L{i}"
        titulo = l.get("titulo") or "Sem título"
        autor = l.get("autor") or ""
        qtd = l.get("estoque", l.get("quantidade", "—"))
        taxa = float(l.get("taxa_padrao") or 0.0)
        autor_txt = f" ({autor})" if autor else ""
        origem = (l.get("origem") or "COMPRA").upper()
        pat = float(l.get("valor_patrimonio") or 0.0)
        pat_txt = "DOAÇÃO" if origem == "DOACAO" else f"R$ {pat:.2f}"
        linhas.append(f"{i}. [{cod}] {titulo}{autor_txt} — EST: {qtd} | TAXA: R$ {taxa:.2f} | PAT: {pat_txt}")

    nav: list[InlineKeyboardButton] = []
    if pagina > 0:
        nav.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"lv_acervo:{pagina - 1}"))
    if pagina < total_paginas - 1:
        nav.append(InlineKeyboardButton("Próxima ➡️", callback_data=f"lv_acervo:{pagina + 1}"))

    rows: list[list[InlineKeyboardButton]] = []
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("✏️ Ajustar Estoque", callback_data="lv_ajustar")])
    rows.append([InlineKeyboardButton("⬅️ Voltar", callback_data="mod_livros")])
    return "\n".join(linhas), InlineKeyboardMarkup(rows)


def _executar_ajuste_livro_db(codigo: str, quantidade: int, modo: str = "set") -> str:
    cod = codigo.strip().upper()
    for nome_fn in ("ajustar_estoque_livro", "atualizar_estoque_livro", "set_estoque_livro"):
        fn = getattr(db, nome_fn, None)
        if callable(fn):
            try:
                return fn(cod, quantidade, modo)
            except TypeError:
                return fn(cod, quantidade)
    return (
        f"⚠️ Função de ajuste de estoque de livro não encontrada em database.py "
        f"(solicitado: {cod}, {modo}={quantidade})."
    )


def _resumo_patrimonial_fallback() -> str:
    livros = listar_livros(False)
    abertas = obter_locacoes_abertas()
    locados_por_cod: dict[str, int] = {}
    taxa_pendente = 0.0
    for loc in abertas:
        cod = (loc.get("codigo_livro") or "").strip().upper()
        if cod:
            locados_por_cod[cod] = locados_por_cod.get(cod, 0) + 1
        if (loc.get("status_pagamento") or "").upper() == "PENDENTE":
            taxa_pendente += float(loc.get("taxa_cobrada") or 0.0)

    total_est = sum(max(0, int(l.get("estoque") or 0)) for l in livros)
    total_loc = sum(locados_por_cod.values())
    patrimonio_livros = sum(
        (max(0, int(l.get("estoque") or 0)) + locados_por_cod.get((l.get("codigo") or "").upper(), 0))
        * float(l.get("valor_patrimonio") or 0.0)
        for l in livros
    )

    prods = listar_produtos_resumo()
    qtd_prods = sum(max(0, int(p.get("estoque") or 0)) for p in prods)
    valor_prods = sum(
        max(0, int(p.get("estoque") or 0)) * float(p.get("preco_venda") or 0.0)
        for p in prods
    )
    return (
        "📈 RESUMO PATRIMONIAL (ESTOQUE + LOCADOS)\n\n"
        f"📚 LIVROS:\n"
        f"• Em estoque: {total_est} UN.\n"
        f"• Locados (abertos): {total_loc} UN.\n"
        f"• Total real de exemplares: {total_est + total_loc} UN.\n"
        f"• Patrimônio de compra: R$ {patrimonio_livros:.2f}\n"
        f"• Taxas pendentes a receber: R$ {taxa_pendente:.2f}\n\n"
        f"🛍️ PRODUTOS:\n"
        f"• Em estoque: {qtd_prods} UN.\n"
        f"• Valor estimado de venda: R$ {valor_prods:.2f}"
    )


def _chamar_add_livro(titulo: str, autor: str, taxa: float, codigo: str, origem: str, patrimonio: float) -> str:
    try:
        return add_livro(titulo, autor, taxa, codigo, origem=origem, valor_patrimonio=patrimonio)
    except TypeError:
        return add_livro(titulo, autor, taxa, codigo)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    admin = is_admin(update)
    await render_view(update, "STORE NOVA VIDA — MENU PRINCIPAL:", menu_principal_kb(admin))


async def cmd_meuid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message and update.effective_chat:
        await update.message.reply_text(f"SEU CHAT_ID: {update.effective_chat.id}")


async def cmd_cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    if update.callback_query:
        await update.callback_query.answer("Cancelado")
    await render_view(update, "OPERAÇÃO CANCELADA.", menu_principal_kb(is_admin(update)))
    return ConversationHandler.END


async def nav_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data or ""
    admin = is_admin(update)

    if data == "menu_home":
        await render_view(update, "STORE NOVA VIDA — MENU PRINCIPAL:", menu_principal_kb(admin))
    elif data == "mod_caixa":
        if not admin:
            await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_principal_kb(False))
            return
        await render_view(update, "💰 MÓDULO: CAIXA (VENDAS E COMPRAS)", menu_caixa_kb())
    elif data == "mod_compra_despesa":
        if not admin:
            return
        await render_view(update, "💰 CAIXA > COMPRA / DESPESA", menu_compra_despesa_kb())
    elif data == "cx_prestacao":
        if not admin:
            return
        txt = await asyncio.to_thread(prestacao_contas_saidas, True)
        await render_view(update, txt, menu_compra_despesa_kb())
    elif data == "cx_saldo":
        if not admin:
            return
        txt = await asyncio.to_thread(saldo_do_dia)
        await render_view(update, txt, menu_caixa_kb())
    elif data == "mod_estoque":
        if not admin:
            await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_principal_kb(False))
            return
        await render_view(update, "📦 MÓDULO: ESTOQUE", menu_estoque_kb())
    elif data == "mod_consulta_prod":
        await render_view(update, "🔍 CONSULTAR PRODUTO — ESCOLHA O MODO:", submenu_consulta_produto_kb())
    elif data == "est_catalogo":
        try:
            txt = await asyncio.to_thread(consultar_estoque, None)
        except Exception as exc:
            logger.exception("Erro ao ler catálogo: %s", exc)
            txt = "⚠️ ERRO AO LER O CATÁLOGO. Tente novamente."
        kb = menu_estoque_kb() if admin else menu_livros_kb(False)
        await send_long_text(update, txt, kb)
    elif data == "mod_livros":
        await render_view(update, "📚 MÓDULO: LOCAÇÃO DE LIVROS", menu_livros_kb(admin))
    elif data.startswith("lv_acervo:"):
        try:
            pagina = int(data.split(":")[1])
        except (IndexError, ValueError):
            pagina = 0
        try:
            livros = await asyncio.to_thread(listar_livros, False)
        except TypeError:
            livros = await asyncio.to_thread(listar_livros)
        if not livros:
            await render_view(update, "📚 NENHUM LIVRO CADASTRADO.", menu_livros_kb(admin))
            return
        txt, kb = _formatar_acervo_livros(livros, pagina)
        await send_long_text(update, txt, kb)
    elif data == "lv_lista":
        txt = await asyncio.to_thread(listar_locacoes_ativas)
        await render_view(update, txt, menu_livros_kb(admin))
    elif data == "mod_rel":
        if not admin:
            await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_principal_kb(False))
            return
        await render_view(update, "📊 MÓDULO: RELATÓRIOS DE ATIVIDADES", menu_relatorios_kb())
    elif data == "rel_hoje":
        if not admin:
            return
        txt = await asyncio.to_thread(resumo_hoje)
        await render_view(update, txt, menu_relatorios_kb())
    elif data == "rel_mes":
        if not admin:
            return
        txt = await asyncio.to_thread(fechamento_mensal)
        await render_view(update, txt, menu_relatorios_kb())
    elif data == "rel_patrimonio":
        if not admin:
            return
        fn = _db_resumo_patrimonial or _resumo_patrimonial_fallback
        txt = await asyncio.to_thread(fn)
        await render_view(update, txt, menu_relatorios_kb())
    elif data == "rel_csv":
        if not admin:
            return
        raw = await asyncio.to_thread(exportar_movimentacoes_csv)
        arquivo = InputFile(io.BytesIO(raw), filename="movimentacoes_store_nova_vida.csv")
        await q.message.reply_document(
            document=arquivo,
            caption="📑 EXPORTAÇÃO CSV PRONTA PARA ABRIR NO EXCEL/SHEETS.",
        )
        await render_view(update, "📊 MÓDULO: RELATÓRIOS DE ATIVIDADES", menu_relatorios_kb())


# --- Fluxo: Nova Venda ---
async def venda_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    if not is_admin(update):
        await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_principal_kb(False))
        return ConversationHandler.END
    context.user_data.clear()
    prods = await asyncio.to_thread(listar_produtos_resumo)
    context.user_data["venda_prods"] = prods
    rows = [
        [InlineKeyboardButton(f"{p['nome']} ({p['estoque']} UN. | R$ {p['preco_venda']:.2f})"[:64], callback_data=f"vp:{i}")]
        for i, p in enumerate(prods[:20])
    ]
    rows.append(btn_cancelar())
    await render_view(update, "➕ NOVA VENDA — SELECIONE O PRODUTO OU DIGITE O NOME:", InlineKeyboardMarkup(rows))
    return VENDA_PROD


async def venda_pick_prod(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    prods = context.user_data.get("venda_prods") or []
    try:
        idx = int(q.data.split(":")[1])
        p = prods[idx]
    except (IndexError, ValueError):
        await render_view(update, "LISTA DESATUALIZADA. TENTE NOVAMENTE.", menu_caixa_kb())
        return ConversationHandler.END
    context.user_data["v_nome"] = p["nome"]
    context.user_data["v_unit"] = p["preco_venda"]
    await render_view(
        update,
        f"PRODUTO: {p['nome']} (ESTOQUE: {p['estoque']} UN. | UNIT.: R$ {p['preco_venda']:.2f})\nDIGITE A QUANTIDADE:",
        InlineKeyboardMarkup([btn_cancelar()]),
    )
    return VENDA_QTD


async def venda_txt_prod(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["v_nome"] = update.message.text.strip().upper()
    context.user_data["v_unit"] = 0.0
    await render_view(update, "DIGITE A QUANTIDADE:", InlineKeyboardMarkup([btn_cancelar()]))
    return VENDA_QTD


async def venda_qtd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        qtd = int(update.message.text.strip())
        if qtd <= 0:
            raise ValueError
    except ValueError:
        await render_view(update, "QUANTIDADE INVÁLIDA. DIGITE UM INTEIRO > 0:", InlineKeyboardMarkup([btn_cancelar()]))
        return VENDA_QTD
    context.user_data["v_qtd"] = qtd
    sug = context.user_data.get("v_unit", 0.0) * qtd
    extra = f"\nSUGESTÃO: R$ {sug:.2f}" if sug > 0 else ""
    await render_view(update, f"DIGITE O VALOR TOTAL EM R$:{extra}", InlineKeyboardMarkup([btn_cancelar()]))
    return VENDA_VALOR


async def venda_valor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = float(update.message.text.strip().replace(",", "."))
        if val < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "VALOR INVÁLIDO. DIGITE NOVAMENTE:", InlineKeyboardMarkup([btn_cancelar()]))
        return VENDA_VALOR
    context.user_data["v_valor"] = val
    await render_view(update, "ESCOLHA A FORMA DE PAGAMENTO:", pagamento_kb("vpag"))
    return VENDA_PAG


async def venda_pag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    pag = q.data.split(":")[1].upper()
    context.user_data["v_pag"] = pag
    d = context.user_data
    resumo = (
        f"CONFIRMAR VENDA?\n"
        f"• PRODUTO: {d.get('v_nome')}\n"
        f"• QTD: {d.get('v_qtd')} UN.\n"
        f"• VALOR: R$ {d.get('v_valor', 0):.2f}\n"
        f"• PAGAMENTO: {pag}"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirmar", callback_data="vconf:sim"), InlineKeyboardButton("❌ Cancelar", callback_data="flow_cancel")]
    ])
    await render_view(update, resumo, kb)
    return VENDA_CONF


async def venda_conf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    d = context.user_data
    if not d.get("v_nome") or d.get("v_qtd") is None:
        context.user_data.clear()
        await render_view(update, "SESSÃO REINICIADA.", menu_caixa_kb())
        return ConversationHandler.END
    msg = await asyncio.to_thread(
        registrar_movimentacao, "VENDA", d["v_nome"], d["v_qtd"], d.get("v_valor", 0.0), d.get("v_pag", "PIX"), "VENDA"
    )
    context.user_data.clear()
    await render_view(update, msg, menu_caixa_kb())
    return ConversationHandler.END


# --- Fluxo: Nova Compra / Despesa ---
async def compra_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    if not is_admin(update):
        await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_principal_kb(False))
        return ConversationHandler.END
    context.user_data.clear()
    await render_view(update, "➖ NOVA COMPRA / DESPESA — DIGITE DESCRIÇÃO OU FORNECEDOR:", InlineKeyboardMarkup([btn_cancelar()]))
    return COMPRA_DESC


async def compra_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["c_desc"] = update.message.text.strip().upper()
    await render_view(update, "DIGITE O VALOR DA SAÍDA EM R$:", InlineKeyboardMarkup([btn_cancelar()]))
    return COMPRA_VALOR


async def compra_valor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = float(update.message.text.strip().replace(",", "."))
        if val < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "VALOR INVÁLIDO. DIGITE NOVAMENTE:", InlineKeyboardMarkup([btn_cancelar()]))
        return COMPRA_VALOR
    context.user_data["c_valor"] = val
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("REPOSIÇÃO DE ESTOQUE", callback_data="ccat:REPOSIÇÃO DE ESTOQUE")],
        [InlineKeyboardButton("DESPESA FIXA", callback_data="ccat:DESPESA FIXA")],
        btn_cancelar(),
    ])
    await render_view(update, "SELECIONE A CATEGORIA:", kb)
    return COMPRA_CAT


async def compra_cat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    cat = q.data.split(":", 1)[1].upper()
    context.user_data["c_cat"] = cat
    d = context.user_data
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirmar", callback_data="cconf:sim"), InlineKeyboardButton("❌ Cancelar", callback_data="flow_cancel")]
    ])
    await render_view(
        update,
        f"CONFIRMAR SAÍDA?\n• DESCRIÇÃO: {d.get('c_desc')}\n• VALOR: R$ {d.get('c_valor', 0):.2f}\n• CATEGORIA: {cat}",
        kb,
    )
    return COMPRA_CONF


async def compra_conf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    d = context.user_data
    if not d.get("c_desc"):
        context.user_data.clear()
        await render_view(update, "SESSÃO REINICIADA.", menu_compra_despesa_kb())
        return ConversationHandler.END
    msg = await asyncio.to_thread(
        registrar_movimentacao, "COMPRA", d["c_desc"], 1, d.get("c_valor", 0.0), "SAÍDA", d.get("c_cat", "DESPESA FIXA")
    )
    context.user_data.clear()
    await render_view(update, msg, menu_compra_despesa_kb())
    return ConversationHandler.END


# --- Fluxo: Estoque ---
async def est_consulta_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    await render_view(update, "🔎 DIGITE O NOME OU CÓDIGO DO PRODUTO:", InlineKeyboardMarkup([btn_cancelar()]))
    return EST_CONSULTA


async def est_consulta_exec(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = await asyncio.to_thread(consultar_estoque, update.message.text.strip().upper())
    await render_view(update, txt, submenu_consulta_produto_kb() if is_admin(update) else menu_livros_kb(False))
    return ConversationHandler.END


async def est_entrada_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    if not is_admin(update):
        await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_principal_kb(False))
        return ConversationHandler.END
    await render_view(update, "📥 ENTRADA DE MERCADORIA — DIGITE NOME OU CÓDIGO:", InlineKeyboardMarkup([btn_cancelar()]))
    return EST_ENT_PROD


async def est_entrada_prod(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["e_prod"] = update.message.text.strip().upper()
    await render_view(update, "DIGITE A QUANTIDADE A SOMAR NO ESTOQUE:", InlineKeyboardMarkup([btn_cancelar()]))
    return EST_ENT_QTD


async def est_entrada_qtd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        qtd = int(update.message.text.strip())
        if qtd <= 0:
            raise ValueError
    except ValueError:
        await render_view(update, "QUANTIDADE INVÁLIDA:", InlineKeyboardMarkup([btn_cancelar()]))
        return EST_ENT_QTD
    msg = await asyncio.to_thread(entrada_mercadoria, context.user_data["e_prod"], qtd, False, 0.0)
    context.user_data.clear()
    await render_view(update, msg, menu_estoque_kb())
    return ConversationHandler.END


async def add_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    if not is_admin(update):
        await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_principal_kb(False))
        return ConversationHandler.END
    context.user_data.clear()
    await render_view(update, "➕ CADASTRAR PRODUTO — DIGITE O NOME:", InlineKeyboardMarkup([btn_cancelar()]))
    return ADD_NOME


async def add_nome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["a_nome"] = update.message.text.strip().upper()
    await render_view(update, "PREÇO DE CUSTO (EX.: 25.00):", InlineKeyboardMarkup([btn_cancelar()]))
    return ADD_CUSTO


async def add_custo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = float(update.message.text.strip().replace(",", "."))
        if val < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "PREÇO DE CUSTO INVÁLIDO. DIGITE NOVAMENTE (EX.: 25.00):", InlineKeyboardMarkup([btn_cancelar()]))
        return ADD_CUSTO
    context.user_data["a_custo"] = val
    await render_view(update, "PREÇO DE VENDA (EX.: 50.00):", InlineKeyboardMarkup([btn_cancelar()]))
    return ADD_VENDA


async def add_venda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = float(update.message.text.strip().replace(",", "."))
        if val < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "PREÇO DE VENDA INVÁLIDO. DIGITE NOVAMENTE (EX.: 50.00):", InlineKeyboardMarkup([btn_cancelar()]))
        return ADD_VENDA
    context.user_data["a_venda"] = val
    await render_view(update, "ESTOQUE INICIAL (EX.: 10):", InlineKeyboardMarkup([btn_cancelar()]))
    return ADD_EST


async def add_est(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        est = int(update.message.text.strip())
        if est < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "ESTOQUE INVÁLIDO. DIGITE UM INTEIRO >= 0:", InlineKeyboardMarkup([btn_cancelar()]))
        return ADD_EST
    d = context.user_data
    msg = await asyncio.to_thread(add_produto, d["a_nome"], d["a_custo"], d["a_venda"], est)
    context.user_data.clear()
    await render_view(update, msg, menu_estoque_kb())
    return ConversationHandler.END


# --- Fluxo: Cadastrar Livro ---
async def liv_add_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    if not is_admin(update):
        await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_livros_kb(False))
        return ConversationHandler.END
    context.user_data.clear()
    await render_view(update, "➕ CADASTRAR LIVRO — DIGITE O TÍTULO:", InlineKeyboardMarkup([btn_cancelar()]))
    return LIV_ADD_TITULO


async def liv_add_titulo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    titulo = update.message.text.strip().upper()
    if not titulo:
        await render_view(update, "TÍTULO INVÁLIDO. DIGITE NOVAMENTE:", InlineKeyboardMarkup([btn_cancelar()]))
        return LIV_ADD_TITULO
    context.user_data["l_titulo"] = titulo
    await render_view(update, "DIGITE O AUTOR (OU '-' PARA NÃO INFORMADO):", InlineKeyboardMarkup([btn_cancelar()]))
    return LIV_ADD_AUTOR


async def liv_add_autor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip().upper()
    context.user_data["l_autor"] = "" if txt in ("", "-") else txt
    await render_view(update, "TAXA PADRÃO DE LOCAÇÃO EM R$ (EX.: 5.00 OU 0):", InlineKeyboardMarkup([btn_cancelar()]))
    return LIV_ADD_TAXA


async def liv_add_taxa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        taxa = float(update.message.text.strip().replace(",", "."))
        if taxa < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "VALOR INVÁLIDO. DIGITE NOVAMENTE:", InlineKeyboardMarkup([btn_cancelar()]))
        return LIV_ADD_TAXA
    context.user_data["l_taxa"] = taxa
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🛒 Compra (informar valor)", callback_data="lorig:COMPRA"),
            InlineKeyboardButton("🎁 Doação / Adoção", callback_data="lorig:DOACAO"),
        ],
        btn_cancelar(),
    ])
    await render_view(update, "QUAL A ORIGEM DO LIVRO?", kb)
    return LIV_ADD_ORIGEM


async def liv_add_origem(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    origem = q.data.split(":", 1)[1].upper()
    context.user_data["l_origem"] = origem
    if origem == "DOACAO":
        context.user_data["l_patrimonio"] = 0.0
        await render_view(update, "CÓDIGO DO LIVRO (OU '-' PARA GERAR AUTOMÁTICO):", InlineKeyboardMarkup([btn_cancelar()]))
        return LIV_ADD_COD
    await render_view(update, "VALOR DE COMPRA / PATRIMÔNIO EM R$ (EX.: 45.00):", InlineKeyboardMarkup([btn_cancelar()]))
    return LIV_ADD_PATRIMONIO


async def liv_add_patrimonio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = float(update.message.text.strip().replace(",", "."))
        if val < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "VALOR INVÁLIDO. DIGITE NOVAMENTE (EX.: 45.00):", InlineKeyboardMarkup([btn_cancelar()]))
        return LIV_ADD_PATRIMONIO
    context.user_data["l_patrimonio"] = val
    await render_view(update, "CÓDIGO DO LIVRO (OU '-' PARA GERAR AUTOMÁTICO):", InlineKeyboardMarkup([btn_cancelar()]))
    return LIV_ADD_COD


async def liv_add_cod(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip().upper()
    codigo = "" if txt in ("", "-") else txt
    d = context.user_data
    msg = await asyncio.to_thread(
        _chamar_add_livro,
        d.get("l_titulo", ""),
        d.get("l_autor", ""),
        d.get("l_taxa", 0.0),
        codigo,
        d.get("l_origem", "COMPRA"),
        d.get("l_patrimonio", 0.0),
    )
    context.user_data.clear()
    await render_view(update, msg, menu_livros_kb(is_admin(update)))
    return ConversationHandler.END


# --- Fluxo: Ajustar Estoque de Livro ---
async def liv_aj_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    if not is_admin(update):
        await render_view(update, "ACESSO RESTRITO AOS ADMINISTRADORES.", menu_livros_kb(False))
        return ConversationHandler.END
    context.user_data.clear()
    livros = await asyncio.to_thread(listar_livros, False)
    context.user_data["aj_livros"] = livros
    rows = [
        [InlineKeyboardButton(f"{l.get('codigo') or i} - {l.get('titulo')}"[:64], callback_data=f"laj:{i}")]
        for i, l in enumerate(livros[:20])
    ]
    rows.append(btn_cancelar())
    await render_view(
        update,
        "✏️ AJUSTAR ESTOQUE DE LIVRO — SELECIONE OU DIGITE O CÓDIGO:",
        InlineKeyboardMarkup(rows),
    )
    return LIV_AJ_COD


async def liv_aj_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    livros = context.user_data.get("aj_livros") or []
    try:
        idx = int(q.data.split(":")[1])
        livro = livros[idx]
    except (IndexError, ValueError):
        await render_view(update, "LISTA DESATUALIZADA. TENTE NOVAMENTE.", menu_livros_kb(True))
        return ConversationHandler.END
    cod = livro.get("codigo") or livro.get("titulo")
    context.user_data["aj_cod"] = cod
    await render_view(
        update,
        f"LIVRO: {livro.get('titulo')} [{cod}]\nDIGITE A NOVA QUANTIDADE (>= 0) OU +N / -N (EX.: +2, -1, 5):",
        InlineKeyboardMarkup([btn_cancelar()]),
    )
    return LIV_AJ_QTD


async def liv_aj_cod_txt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cod = update.message.text.strip().upper()
    if not cod:
        await render_view(update, "CÓDIGO INVÁLIDO:", InlineKeyboardMarkup([btn_cancelar()]))
        return LIV_AJ_COD
    context.user_data["aj_cod"] = cod
    await render_view(
        update,
        f"CÓDIGO: {cod}\nDIGITE A NOVA QUANTIDADE (>= 0) OU +N / -N (EX.: +2, -1, 5):",
        InlineKeyboardMarkup([btn_cancelar()]),
    )
    return LIV_AJ_QTD


async def liv_aj_qtd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip().replace(" ", "")
    try:
        if raw.startswith(("+", "-")):
            delta = int(raw)
            msg = await asyncio.to_thread(_executar_ajuste_livro_db, context.user_data["aj_cod"], delta, "delta")
        else:
            qtd = int(raw)
            if qtd < 0:
                raise ValueError
            msg = await asyncio.to_thread(_executar_ajuste_livro_db, context.user_data["aj_cod"], qtd, "set")
    except ValueError:
        await render_view(update, "VALOR INVÁLIDO. USE INTEIRO >= 0 OU +N / -N:", InlineKeyboardMarkup([btn_cancelar()]))
        return LIV_AJ_QTD
    context.user_data.clear()
    await render_view(update, msg, menu_livros_kb(is_admin(update)))
    return ConversationHandler.END


# --- Fluxo: Locação de Livros ---
async def emp_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    livros = await asyncio.to_thread(listar_livros, True)
    context.user_data["emp_livros"] = livros
    rows = [
        [InlineKeyboardButton(f"{l['codigo'] or i} - {l['titulo']}"[:64], callback_data=f"lp:{i}")]
        for i, l in enumerate(livros[:20])
    ]
    rows.append(btn_cancelar())
    await render_view(update, "📖 NOVO EMPRÉSTIMO — ESCOLHA O LIVRO OU DIGITE O CÓDIGO:", InlineKeyboardMarkup(rows))
    return EMP_LIVRO


async def emp_pick_livro(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    livros = context.user_data.get("emp_livros") or []
    try:
        idx = int(q.data.split(":")[1])
        livro = livros[idx]
    except (IndexError, ValueError):
        await render_view(update, "LISTA DESATUALIZADA. TENTE NOVAMENTE.", menu_livros_kb(is_admin(update)))
        return ConversationHandler.END
    context.user_data["emp_cod"] = livro["codigo"] or livro["titulo"]
    context.user_data["emp_taxa_padrao"] = livro["taxa_padrao"]
    await render_view(update, f"LIVRO: {livro['titulo']}\nDIGITE O NOME DO CLIENTE:", InlineKeyboardMarkup([btn_cancelar()]))
    return EMP_CLIENTE


async def emp_txt_livro(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["emp_cod"] = update.message.text.strip().upper()
    context.user_data["emp_taxa_padrao"] = 0.0
    await render_view(update, "DIGITE O NOME DO CLIENTE:", InlineKeyboardMarkup([btn_cancelar()]))
    return EMP_CLIENTE


async def emp_cliente(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["emp_cli"] = update.message.text.strip().upper()
    await render_view(update, "PRAZO EM DIAS PARA DEVOLUÇÃO (EX.: 7):", InlineKeyboardMarkup([btn_cancelar()]))
    return EMP_DIAS


async def emp_dias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        dias = int(update.message.text.strip())
        if dias <= 0:
            raise ValueError
    except ValueError:
        await render_view(update, "PRAZO INVÁLIDO. DIGITE UM INTEIRO > 0:", InlineKeyboardMarkup([btn_cancelar()]))
        return EMP_DIAS
    context.user_data["emp_dias"] = dias
    sug = context.user_data.get("emp_taxa_padrao", 0.0)
    await render_view(update, f"TAXA DE LOCAÇÃO EM R$ (0 PARA GRATUITA | SUGERIDA: {sug:.2f}):", InlineKeyboardMarkup([btn_cancelar()]))
    return EMP_TAXA


async def emp_taxa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        taxa = float(update.message.text.strip().replace(",", "."))
        if taxa < 0:
            raise ValueError
    except ValueError:
        await render_view(update, "TAXA INVÁLIDA. DIGITE NOVAMENTE:", InlineKeyboardMarkup([btn_cancelar()]))
        return EMP_TAXA
    context.user_data["emp_taxa"] = taxa
    if taxa <= 0:
        d = context.user_data
        msg = await asyncio.to_thread(
            registrar_emprestimo, d["emp_cod"], d["emp_cli"], d["emp_dias"], 0.0, "GRATUITA", "GRATUITA"
        )
        context.user_data.clear()
        await render_view(update, msg, menu_livros_kb(is_admin(update)))
        return ConversationHandler.END

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💳 Pagar agora", callback_data="emom:agora"),
            InlineKeyboardButton("⏳ Pagar no retorno", callback_data="emom:retorno"),
        ],
        btn_cancelar(),
    ])
    await render_view(update, f"TAXA: R$ {taxa:.2f}\nQUANDO SERÁ O PAGAMENTO?", kb)
    return EMP_MOMENTO_PAG


async def emp_momento_pag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    escolha = q.data.split(":", 1)[1]
    if escolha == "retorno":
        d = context.user_data
        msg = await asyncio.to_thread(
            registrar_emprestimo,
            d["emp_cod"],
            d["emp_cli"],
            d["emp_dias"],
            d.get("emp_taxa", 0.0),
            "PENDENTE",
            "PENDENTE",
        )
        context.user_data.clear()
        await render_view(update, msg, menu_livros_kb(is_admin(update)))
        return ConversationHandler.END

    await render_view(update, "ESCOLHA A FORMA DE PAGAMENTO:", pagamento_kb("epag"))
    return EMP_PAG


async def emp_pag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    pag = q.data.split(":", 1)[1].upper()
    d = context.user_data
    msg = await asyncio.to_thread(
        registrar_emprestimo, d["emp_cod"], d["emp_cli"], d["emp_dias"], d.get("emp_taxa", 0.0), pag, "PAGO"
    )
    context.user_data.clear()
    await render_view(update, msg, menu_livros_kb(is_admin(update)))
    return ConversationHandler.END


async def dev_inicio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    abertas = await asyncio.to_thread(obter_locacoes_abertas)
    if not abertas:
        await render_view(update, "NENHUM LIVRO ALUGADO NO MOMENTO.", menu_livros_kb(is_admin(update)))
        return ConversationHandler.END

    context.user_data["dev_locs"] = abertas
    rows = []
    for i, l in enumerate(abertas[:20]):
        marc = "⏰" if l["atrasado"] else "📖"
        if l["status_pagamento"] == "PENDENTE":
            pag_icon = "⏳ PENDENTE"
        elif l["status_pagamento"] == "PAGO":
            pag_icon = "✅ PAGO"
        else:
            pag_icon = "🆓"
        texto_btn = f"{marc} {l['titulo_livro']} [{pag_icon}] — {l['cliente']}"[:64]
        rows.append([InlineKeyboardButton(texto_btn, callback_data=f"dv:{i}")])
    rows.append(btn_cancelar())

    await render_view(
        update,
        "🔄 DEVOLUÇÃO — SELECIONE O LIVRO LOCADO (OU DIGITE O CÓDIGO/ID):",
        InlineKeyboardMarkup(rows),
    )
    return DEV_LIVRO


async def dev_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    abertas = context.user_data.get("dev_locs") or []
    try:
        idx = int(q.data.split(":")[1])
        loc = abertas[idx]
    except (IndexError, ValueError):
        context.user_data.clear()
        await render_view(update, "LISTA ATUALIZADA. TENTE NOVAMENTE.", menu_livros_kb(is_admin(update)))
        return ConversationHandler.END

    alvo = loc["id_locacao"] or loc["codigo_livro"] or loc["titulo_livro"]
    context.user_data["dev_alvo"] = alvo
    pendente = loc["status_pagamento"] == "PENDENTE"
    context.user_data["dev_quitar_pendente"] = pendente

    if pendente or loc["atrasado"]:
        status_txt = (
            f"⏳ PAGAMENTO PENDENTE (R$ {loc['taxa_cobrada']:.2f})"
            if pendente
            else "✅ PAGAMENTO JÁ REALIZADO"
        )
        atraso_txt = " | ⏰ EM ATRASO (SUJEITO A MULTA)" if loc["atrasado"] else ""
        await render_view(
            update,
            f"DEVOLUÇÃO: {loc['titulo_livro']}\nSTATUS: {status_txt}{atraso_txt}\nESCOLHA A FORMA DE PAGAMENTO NO RETORNO:",
            pagamento_kb("dpag"),
        )
        return DEV_PAG

    msg = await asyncio.to_thread(registrar_devolucao, alvo, "PIX", False)
    context.user_data.clear()
    await render_view(update, f"✅ PAGAMENTO JÁ REALIZADO\n{msg}", menu_livros_kb(is_admin(update)))
    return ConversationHandler.END


async def dev_pag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "flow_cancel":
        return await cmd_cancelar(update, context)
    pag = q.data.split(":", 1)[1].upper()
    alvo = context.user_data.get("dev_alvo", "")
    quitar = bool(context.user_data.get("dev_quitar_pendente"))
    msg = await asyncio.to_thread(registrar_devolucao, alvo, pag, quitar)
    context.user_data.clear()
    await render_view(update, msg, menu_livros_kb(is_admin(update)))
    return ConversationHandler.END


async def dev_exec(update: Update, context: ContextTypes.DEFAULT_TYPE):
    alvo = update.message.text.strip().upper()
    if not alvo:
        await render_view(update, "CÓDIGO/ID INVÁLIDO:", InlineKeyboardMarkup([btn_cancelar()]))
        return DEV_LIVRO
    msg = await asyncio.to_thread(registrar_devolucao, alvo, "PIX", True)
    context.user_data.clear()
    await render_view(update, msg, menu_livros_kb(is_admin(update)))
    return ConversationHandler.END


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Erro no bot: %s", context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ Ocorreu um erro ao processar a solicitação. Use /cancelar ou /start."
            )
        except Exception:
            pass


async def post_init(application: Application):
    await application.bot.set_my_commands([
        BotCommand("start", "Menu principal"),
        BotCommand("menu", "Abrir menu"),
        BotCommand("meuid", "Ver meu Chat ID"),
        BotCommand("cancelar", "Cancelar operação atual"),
    ])


def main():
    token = (os.getenv("TELEGRAM_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("Defina TELEGRAM_TOKEN (ou TELEGRAM_BOT_TOKEN).")

    try:
        init_db()
    except Exception as exc:
        logger.warning("init_db falhou no startup (tentará na 1ª requisição): %s", exc)

    app = ApplicationBuilder().token(token).post_init(post_init).build()

    cancel_fb = [CommandHandler("cancelar", cmd_cancelar), CallbackQueryHandler(cmd_cancelar, pattern="^flow_cancel$")]

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(venda_inicio, pattern="^cx_venda$")],
        states={
            VENDA_PROD: [CallbackQueryHandler(venda_pick_prod, pattern="^(vp:\\d+|flow_cancel)$"), MessageHandler(filters.TEXT & ~filters.COMMAND, venda_txt_prod)],
            VENDA_QTD: [MessageHandler(filters.TEXT & ~filters.COMMAND, venda_qtd)],
            VENDA_VALOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, venda_valor)],
            VENDA_PAG: [CallbackQueryHandler(venda_pag, pattern="^(vpag:.+|flow_cancel)$")],
            VENDA_CONF: [CallbackQueryHandler(venda_conf, pattern="^(vconf:sim|flow_cancel)$")],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(compra_inicio, pattern="^cx_compra$")],
        states={
            COMPRA_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, compra_desc)],
            COMPRA_VALOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, compra_valor)],
            COMPRA_CAT: [CallbackQueryHandler(compra_cat, pattern="^(ccat:.+|flow_cancel)$")],
            COMPRA_CONF: [CallbackQueryHandler(compra_conf, pattern="^(cconf:sim|flow_cancel)$")],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(est_consulta_inicio, pattern="^est_consulta$")],
        states={EST_CONSULTA: [MessageHandler(filters.TEXT & ~filters.COMMAND, est_consulta_exec)]},
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(est_entrada_inicio, pattern="^est_entrada$")],
        states={
            EST_ENT_PROD: [MessageHandler(filters.TEXT & ~filters.COMMAND, est_entrada_prod)],
            EST_ENT_QTD: [MessageHandler(filters.TEXT & ~filters.COMMAND, est_entrada_qtd)],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(add_inicio, pattern="^est_add$")],
        states={
            ADD_NOME: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_nome)],
            ADD_CUSTO: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_custo)],
            ADD_VENDA: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_venda)],
            ADD_EST: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_est)],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(liv_add_inicio, pattern="^lv_add$")],
        states={
            LIV_ADD_TITULO: [MessageHandler(filters.TEXT & ~filters.COMMAND, liv_add_titulo)],
            LIV_ADD_AUTOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, liv_add_autor)],
            LIV_ADD_TAXA: [MessageHandler(filters.TEXT & ~filters.COMMAND, liv_add_taxa)],
            LIV_ADD_ORIGEM: [CallbackQueryHandler(liv_add_origem, pattern="^(lorig:.+|flow_cancel)$")],
            LIV_ADD_PATRIMONIO: [MessageHandler(filters.TEXT & ~filters.COMMAND, liv_add_patrimonio)],
            LIV_ADD_COD: [MessageHandler(filters.TEXT & ~filters.COMMAND, liv_add_cod)],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(liv_aj_inicio, pattern="^lv_ajustar$")],
        states={
            LIV_AJ_COD: [CallbackQueryHandler(liv_aj_pick, pattern="^(laj:\\d+|flow_cancel)$"), MessageHandler(filters.TEXT & ~filters.COMMAND, liv_aj_cod_txt)],
            LIV_AJ_QTD: [MessageHandler(filters.TEXT & ~filters.COMMAND, liv_aj_qtd)],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(emp_inicio, pattern="^lv_emp$")],
        states={
            EMP_LIVRO: [CallbackQueryHandler(emp_pick_livro, pattern="^(lp:\\d+|flow_cancel)$"), MessageHandler(filters.TEXT & ~filters.COMMAND, emp_txt_livro)],
            EMP_CLIENTE: [MessageHandler(filters.TEXT & ~filters.COMMAND, emp_cliente)],
            EMP_DIAS: [MessageHandler(filters.TEXT & ~filters.COMMAND, emp_dias)],
            EMP_TAXA: [MessageHandler(filters.TEXT & ~filters.COMMAND, emp_taxa)],
            EMP_MOMENTO_PAG: [CallbackQueryHandler(emp_momento_pag, pattern="^(emom:.+|flow_cancel)$")],
            EMP_PAG: [CallbackQueryHandler(emp_pag, pattern="^(epag:.+|flow_cancel)$")],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(dev_inicio, pattern="^lv_dev$")],
        states={
            DEV_LIVRO: [CallbackQueryHandler(dev_pick, pattern="^(dv:\\d+|flow_cancel)$"), MessageHandler(filters.TEXT & ~filters.COMMAND, dev_exec)],
            DEV_PAG: [CallbackQueryHandler(dev_pag, pattern="^(dpag:.+|flow_cancel)$")],
        },
        fallbacks=cancel_fb,
        per_chat=True,
    ))

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("menu", cmd_start))
    app.add_handler(CommandHandler("meuid", cmd_meuid))
    app.add_handler(CommandHandler("cancelar", cmd_cancelar))
    app.add_handler(CallbackQueryHandler(nav_callbacks))
    app.add_error_handler(error_handler)

    webhook_url = os.getenv("WEBHOOK_URL", "").strip()
    if webhook_url:
        port = int(os.getenv("PORT", "8080"))
        secret = os.getenv("WEBHOOK_SECRET", "store-nova-vida-secret").strip()
        app.run_webhook(
            listen="0.0.0.0",
            port=port,
            url_path="webhook",
            webhook_url=f"{webhook_url.rstrip('/')}/webhook",
            secret_token=secret,
        )
    else:
        app.run_polling()


if __name__ == "__main__":
    main()