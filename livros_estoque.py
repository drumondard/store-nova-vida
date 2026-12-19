import html
import math
import os
import time
from dataclasses import dataclass
from typing import Any

import gspread
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

ABA_LIVROS = os.getenv("SHEETS_ABA_LIVROS", "Livros")
ITENS_POR_PAGINA = 6
CACHE_TTL_SEGUNDOS = 30

ADMIN_USER_IDS = {
    int(uid.strip())
    for uid in os.getenv("ADMIN_USER_IDS", "").split(",")
    if uid.strip().isdigit()
}

_CACHE_LIVROS: dict[str, Any] = {"ts": 0.0, "dados": []}


@dataclass
class Livro:
    linha: int
    codigo: str
    titulo: str
    quantidade: int
    status: str


def _eh_admin(user_id: int | None) -> bool:
    if not ADMIN_USER_IDS:
        return True
    return user_id in ADMIN_USER_IDS


def invalidar_cache_livros() -> None:
    _CACHE_LIVROS["ts"] = 0.0
    _CACHE_LIVROS["dados"] = []


def _normalizar_status(quantidade: int, status_atual: str) -> str:
    status_limpo = (status_atual or "").strip().upper()
    if status_limpo in {"PENDENTE", "ALUGADO", "BLOQUEADO"} and quantidade <= 0:
        return status_limpo
    return "DISPONIVEL" if quantidade > 0 else "SEM_ESTOQUE"


def carregar_livros(worksheet: gspread.Worksheet, forcar_atualizacao: bool = False) -> list[Livro]:
    agora = time.monotonic()
    if (
        not forcar_atualizacao
        and _CACHE_LIVROS["dados"]
        and (agora - _CACHE_LIVROS["ts"]) < CACHE_TTL_SEGUNDOS
    ):
        return _CACHE_LIVROS["dados"]

    valores = worksheet.get_all_values()
    if len(valores) <= 1:
        _CACHE_LIVROS["ts"] = agora
        _CACHE_LIVROS["dados"] = []
        return []

    cabecalho = [c.strip().lower() for c in valores[0]]

    def idx(nome: str, fallback: int) -> int:
        return cabecalho.index(nome) if nome in cabecalho else fallback

    col_codigo = idx("codigo", 0)
    col_titulo = idx("titulo", 1)
    col_qtd = idx("quantidade", 2)
    col_status = idx("status", 3)

    livros: list[Livro] = []
    for numero_linha, linha in enumerate(valores[1:], start=2):
        codigo = linha[col_codigo].strip() if len(linha) > col_codigo else ""
        titulo = linha[col_titulo].strip() if len(linha) > col_titulo else ""
        if not codigo and not titulo:
            continue

        qtd_bruta = linha[col_qtd].strip() if len(linha) > col_qtd else "0"
        try:
            quantidade = max(0, int(float(qtd_bruta.replace(",", "."))))
        except ValueError:
            quantidade = 0

        status = linha[col_status].strip() if len(linha) > col_status else ""
        livros.append(
            Livro(
                linha=numero_linha,
                codigo=codigo or f"L{numero_linha}",
                titulo=titulo or "Sem título",
                quantidade=quantidade,
                status=_normalizar_status(quantidade, status),
            )
        )

    _CACHE_LIVROS["ts"] = agora
    _CACHE_LIVROS["dados"] = livros
    return livros


def ajustar_estoque_livro(
    worksheet: gspread.Worksheet,
    codigo_livro: str,
    delta: int | None = None,
    quantidade_exata: int | None = None,
) -> tuple[bool, str]:
    livros = carregar_livros(worksheet, forcar_atualizacao=True)
    alvo = next((l for l in livros if l.codigo.lower() == codigo_livro.lower()), None)
    if not alvo:
        return False, f"Livro <code>{html.escape(codigo_livro)}</code> não encontrado."

    if quantidade_exata is not None:
        nova_qtd = max(0, quantidade_exata)
    elif delta is not None:
        nova_qtd = max(0, alvo.quantidade + delta)
    else:
        return False, "Informe um ajuste válido."

    novo_status = _normalizar_status(nova_qtd, alvo.status)

    cabecalho = [c.strip().lower() for c in worksheet.row_values(1)]
    col_qtd = (cabecalho.index("quantidade") + 1) if "quantidade" in cabecalho else 3
    col_status = (cabecalho.index("status") + 1) if "status" in cabecalho else 4

    worksheet.update_cell(alvo.linha, col_qtd, nova_qtd)
    worksheet.update_cell(alvo.linha, col_status, novo_status)
    invalidar_cache_livros()

    return True, (
        f"✅ Estoque atualizado: <b>{html.escape(alvo.titulo)}</b> "
        f"(<code>{html.escape(alvo.codigo)}</code>) → <b>{nova_qtd}</b> un. ({novo_status})"
    )


def _obter_worksheet(context: ContextTypes.DEFAULT_TYPE) -> gspread.Worksheet:
    spreadsheet = context.bot_data["spreadsheet"]
    return spreadsheet.worksheet(ABA_LIVROS)


async def mostrar_livros_pagina(
    update: Update, context: ContextTypes.DEFAULT_TYPE, pagina: int = 0
) -> None:
    query = update.callback_query
    await query.answer()

    ws = _obter_worksheet(context)
    livros = carregar_livros(ws)

    if not livros:
        teclado = [[InlineKeyboardButton("↩️ Voltar", callback_data="menu_locacao")]]
        await query.edit_message_text(
            "📚 Nenhum livro cadastrado na aba <code>Livros</code>.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(teclado),
        )
        return

    total_paginas = max(1, math.ceil(len(livros) / ITENS_POR_PAGINA))
    pagina = max(0, min(pagina, total_paginas - 1))
    lote = livros[pagina * ITENS_POR_PAGINA : (pagina + 1) * ITENS_POR_PAGINA]

    total_qtd = sum(l.quantidade for l in livros)
    linhas = [
        f"📚 <b>Acervo Cadastrado</b> — Pág. {pagina + 1}/{total_paginas}",
        f"Títulos: <b>{len(livros)}</b> | Unidades em estoque: <b>{total_qtd}</b>\n",
    ]

    botoes_ajuste: list[list[InlineKeyboardButton]] = []
    for livro in lote:
        emoji = "🟢" if livro.quantidade >= 2 else ("🟡" if livro.quantidade == 1 else "🔴")
        linhas.append(
            f"{emoji} <code>{html.escape(livro.codigo)}</code> "
            f"<b>{html.escape(livro.titulo)}</b> — <b>{livro.quantidade}</b> un."
        )
        botoes_ajuste.append(
            [
                InlineKeyboardButton(
                    f"➖ {livro.codigo}",
                    callback_data=f"livro_adj:{livro.codigo}:-1:{pagina}",
                ),
                InlineKeyboardButton(
                    f"➕ {livro.codigo}",
                    callback_data=f"livro_adj:{livro.codigo}:+1:{pagina}",
                ),
                InlineKeyboardButton(
                    "✏️ Qtd",
                    callback_data=f"livro_set:{livro.codigo}:{pagina}",
                ),
            ]
        )

    nav: list[InlineKeyboardButton] = []
    if pagina > 0:
        nav.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"livros_pag:{pagina - 1}"))
    if pagina < total_paginas - 1:
        nav.append(InlineKeyboardButton("Próxima ➡️", callback_data=f"livros_pag:{pagina + 1}"))

    teclado = botoes_ajuste
    if nav:
        teclado.append(nav)
    teclado.append(
        [
            InlineKeyboardButton("🔄 Atualizar", callback_data=f"livros_sync:{pagina}"),
            InlineKeyboardButton("↩️ Voltar", callback_data="menu_locacao"),
        ]
    )

    await query.edit_message_text(
        "\n".join(linhas),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(teclado),
    )


async def callback_livros(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    dados = query.data or ""

    if dados.startswith("livros_pag:"):
        pagina = int(dados.split(":")[1])
        await mostrar_livros_pagina(update, context, pagina=pagina)
        return

    if dados.startswith("livros_sync:"):
        pagina = int(dados.split(":")[1])
        invalidar_cache_livros()
        await mostrar_livros_pagina(update, context, pagina=pagina)
        return

    if dados.startswith("livro_adj:"):
        _, codigo, delta_str, pagina_str = dados.split(":")
        user_id = update.effective_user.id if update.effective_user else None
        if not _eh_admin(user_id):
            await query.answer("Sem permissão para alterar o estoque.", show_alert=True)
            return

        ws = _obter_worksheet(context)
        ok, msg = ajustar_estoque_livro(ws, codigo, delta=int(delta_str))
        await query.answer("Estoque atualizado!" if ok else "Erro ao atualizar", show_alert=not ok)
        await mostrar_livros_pagina(update, context, pagina=int(pagina_str))
        return

    if dados.startswith("livro_set:"):
        _, codigo, pagina_str = dados.split(":")
        user_id = update.effective_user.id if update.effective_user else None
        if not _eh_admin(user_id):
            await query.answer("Sem permissão para alterar o estoque.", show_alert=True)
            return

        await query.answer()
        context.user_data["aguardando_qtd_livro"] = {
            "codigo": codigo,
            "pagina": int(pagina_str),
        }
        await query.message.reply_text(
            f"Digite a nova quantidade inteira para o livro <code>{html.escape(codigo)}</code> (ex.: <code>0</code>, <code>3</code>):",
            parse_mode="HTML",
        )


async def receber_quantidade_livro(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    pendente = context.user_data.get("aguardando_qtd_livro")
    if not pendente or not update.message:
        return

    texto = (update.message.text or "").strip()
    if not texto.isdigit():
        await update.message.reply_text("Informe apenas um número inteiro igual ou maior que 0.")
        return

    ws = _obter_worksheet(context)
    ok, msg = ajustar_estoque_livro(
        ws, pendente["codigo"], quantidade_exata=int(texto)
    )
    pagina = pendente.get("pagina", 0)
    context.user_data.pop("aguardando_qtd_livro", None)

    teclado = InlineKeyboardMarkup(
        [[InlineKeyboardButton("📚 Ver Acervo", callback_data=f"livros_pag:{pagina}")]]
    )
    await update.message.reply_text(msg, parse_mode="HTML", reply_markup=teclado)