from __future__ import annotations

import csv
import io
import os
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any

import gspread
from google.oauth2.service_account import Credentials

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

ABA_PRODUTOS = os.getenv("SHEETS_ABA_PRODUTOS", "Produtos")
ABA_MOVIMENTACOES = os.getenv("SHEETS_ABA_MOVIMENTACOES", "Movimentacoes")
ABA_LIVROS = os.getenv("SHEETS_ABA_LIVROS", "Livros")
ABA_LOCACOES = os.getenv("SHEETS_ABA_LOCACOES", "Locacoes")

CACHE_TTL_SEGUNDOS = int(os.getenv("SHEETS_CACHE_TTL", "20"))
MULTA_DIA_PADRAO = float(os.getenv("MULTA_DIA_PADRAO", "1.0"))

_LOCK = threading.RLock()
_CLIENT: gspread.Client | None = None
_SPREADSHEET: gspread.Spreadsheet | None = None
_CACHE_ABAS: dict[str, tuple[float, list[list[str]]]] = {}


def _hoje_str() -> str:
    return date.today().strftime("%Y-%m-%d")


def _parse_data(valor: str) -> date | None:
    txt = (valor or "").strip()
    if not txt:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(txt[:19], fmt).date()
        except ValueError:
            continue
    return None


def _parse_float(valor: Any, default: float = 0.0) -> float:
    if valor is None:
        return default
    if isinstance(valor, (int, float)):
        return float(valor)
    txt = str(valor).strip().replace("R$", "").replace(" ", "")
    if not txt:
        return default
    if "," in txt and "." in txt:
        txt = txt.replace(".", "").replace(",", ".")
    else:
        txt = txt.replace(",", ".")
    try:
        return float(txt)
    except ValueError:
        return default


def _parse_int(valor: Any, default: int = 0) -> int:
    return int(round(_parse_float(valor, float(default))))


def _obter_spreadsheet() -> gspread.Spreadsheet:
    global _CLIENT, _SPREADSHEET
    with _LOCK:
        if _SPREADSHEET is not None:
            return _SPREADSHEET

        sheet_id = os.getenv("SHEETS_SPREADSHEET_ID", "").strip()
        if not sheet_id:
            raise RuntimeError("Defina SHEETS_SPREADSHEET_ID nas variáveis de ambiente.")

        cred_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        if cred_path and os.path.exists(cred_path):
            creds = Credentials.from_service_account_file(cred_path, scopes=SCOPES)
            _CLIENT = gspread.authorize(creds)
        else:
            import google.auth

            creds, _ = google.auth.default(scopes=SCOPES)
            _CLIENT = gspread.authorize(creds)

        _SPREADSHEET = _CLIENT.open_by_key(sheet_id)
        return _SPREADSHEET


def _obter_worksheet(nome_aba: str, headers_padrao: list[str] | None = None) -> gspread.Worksheet:
    ss = _obter_spreadsheet()
    try:
        ws = ss.worksheet(nome_aba)
    except gspread.WorksheetNotFound:
        linhas = max(200, len(headers_padrao or []) + 10)
        cols = max(12, len(headers_padrao or []) + 2)
        ws = ss.add_worksheet(title=nome_aba, rows=linhas, cols=cols)
        if headers_padrao:
            ws.append_row(headers_padrao, value_input_option="USER_ENTERED")
        return ws

    if headers_padrao:
        primeira = ws.row_values(1)
        if not primeira:
            ws.append_row(headers_padrao, value_input_option="USER_ENTERED")
    return ws


def invalidar_cache(nome_aba: str | None = None) -> None:
    with _LOCK:
        if nome_aba:
            _CACHE_ABAS.pop(nome_aba, None)
        else:
            _CACHE_ABAS.clear()


def _ler_aba(nome_aba: str, headers_padrao: list[str], forcar: bool = False) -> list[list[str]]:
    with _LOCK:
        agora = time.monotonic()
        cached = _CACHE_ABAS.get(nome_aba)
        if not forcar and cached and (agora - cached[0]) < CACHE_TTL_SEGUNDOS:
            return [list(r) for r in cached[1]]

        ws = _obter_worksheet(nome_aba, headers_padrao)
        valores = ws.get_all_values()
        _CACHE_ABAS[nome_aba] = (agora, [list(r) for r in valores])
        return valores


def _idx_coluna(cabecalho: list[str], candidatos: list[str], fallback: int) -> int:
    mapa = {c.strip().lower(): i for i, c in enumerate(cabecalho)}
    for nome in candidatos:
        if nome.lower() in mapa:
            return mapa[nome.lower()]
    return fallback


def init_db() -> None:
    """Garante a existência das abas e cabeçalhos mínimos no Google Sheets."""
    _obter_worksheet(
        ABA_PRODUTOS,
        ["codigo", "nome", "preco_custo", "preco_venda", "estoque", "status"],
    )
    _obter_worksheet(
        ABA_MOVIMENTACOES,
        ["data", "tipo", "descricao", "qtd", "valor", "pagamento", "categoria"],
    )
    _obter_worksheet(
        ABA_LIVROS,
        ["codigo", "titulo", "autor", "taxa_padrao", "estoque", "status"],
    )
    _obter_worksheet(
        ABA_LOCACOES,
        [
            "id_locacao",
            "codigo_livro",
            "titulo_livro",
            "cliente",
            "data_emprestimo",
            "data_prevista",
            "data_devolucao",
            "taxa_cobrada",
            "forma_pagamento",
            "status_pagamento",
            "status_locacao",
        ],
    )


# --- Produtos & Estoque ---

def listar_produtos_resumo() -> list[dict[str, Any]]:
    headers = ["codigo", "nome", "preco_custo", "preco_venda", "estoque", "status"]
    valores = _ler_aba(ABA_PRODUTOS, headers)
    if len(valores) <= 1:
        return []

    cab = valores[0]
    c_cod = _idx_coluna(cab, ["codigo", "cod"], 0)
    c_nome = _idx_coluna(cab, ["nome", "produto"], 1)
    c_venda = _idx_coluna(cab, ["preco_venda", "venda", "preco"], 3)
    c_est = _idx_coluna(cab, ["estoque", "qtd", "quantidade"], 4)

    itens: list[dict[str, Any]] = []
    for linha in valores[1:]:
        nome = linha[c_nome].strip() if len(linha) > c_nome else ""
        if not nome:
            continue
        itens.append({
            "codigo": linha[c_cod].strip() if len(linha) > c_cod else "",
            "nome": nome,
            "preco_venda": _parse_float(linha[c_venda] if len(linha) > c_venda else 0.0),
            "estoque": _parse_int(linha[c_est] if len(linha) > c_est else 0),
        })
    return itens


def consultar_estoque(filtro: str | None = None) -> str:
    headers = ["codigo", "nome", "preco_custo", "preco_venda", "estoque", "status"]
    valores = _ler_aba(ABA_PRODUTOS, headers)
    if len(valores) <= 1:
        return "📦 CATÁLOGO VAZIO."

    cab = valores[0]
    c_cod = _idx_coluna(cab, ["codigo", "cod"], 0)
    c_nome = _idx_coluna(cab, ["nome", "produto"], 1)
    c_venda = _idx_coluna(cab, ["preco_venda", "venda", "preco"], 3)
    c_est = _idx_coluna(cab, ["estoque", "qtd", "quantidade"], 4)

    termo = (filtro or "").strip().upper()
    sem_est: list[str] = []
    baixo: list[str] = []
    ok_itens: list[str] = []
    valor_total = 0.0

    for linha in valores[1:]:
        cod = linha[c_cod].strip() if len(linha) > c_cod else "-"
        nome = linha[c_nome].strip() if len(linha) > c_nome else ""
        if not nome:
            continue
        if termo and termo not in cod.upper() and termo not in nome.upper():
            continue

        venda = _parse_float(linha[c_venda] if len(linha) > c_venda else 0.0)
        est = _parse_int(linha[c_est] if len(linha) > c_est else 0)
        valor_total += max(0, est) * venda

        item_txt = f"• [{cod}] {nome} — {est} UN. (R$ {venda:.2f})"
        if est <= 0:
            sem_est.append(item_txt)
        elif est <= 2:
            baixo.append(item_txt)
        else:
            ok_itens.append(item_txt)

    total_encontrados = len(sem_est) + len(baixo) + len(ok_itens)
    if total_encontrados == 0:
        return f"🔍 NENHUM PRODUTO ENCONTRADO PARA '{termo}'."

    linhas = [f"📦 ESTOQUE ({total_encontrados} itens) | VALOR ESTIMADO: R$ {valor_total:.2f}"]
    if sem_est:
        linhas.append("\n🔴 SEM ESTOQUE:")
        linhas.extend(sem_est)
    if baixo:
        linhas.append("\n🟡 ESTOQUE BAIXO:")
        linhas.extend(baixo)
    if ok_itens:
        linhas.append("\n🟢 OK:")
        linhas.extend(ok_itens)
    return "\n".join(linhas)


def add_produto(nome: str, custo: float, venda: float, estoque: int) -> str:
    headers = ["codigo", "nome", "preco_custo", "preco_venda", "estoque", "status"]
    ws = _obter_worksheet(ABA_PRODUTOS, headers)
    existentes = _ler_aba(ABA_PRODUTOS, headers, forcar=True)
    prox = len(existentes)
    codigo = f"P{prox:03d}"
    status = "DISPONIVEL" if estoque > 0 else "SEM_ESTOQUE"
    ws.append_row(
        [codigo, nome.strip().upper(), round(custo, 2), round(venda, 2), int(estoque), status],
        value_input_option="USER_ENTERED",
    )
    invalidar_cache(ABA_PRODUTOS)
    return f"✅ PRODUTO CADASTRADO: [{codigo}] {nome.strip().upper()} — {estoque} UN. (R$ {venda:.2f})"


def entrada_mercadoria(produto_ou_cod: str, qtd: int, registrar_caixa: bool = False, valor: float = 0.0) -> str:
    headers = ["codigo", "nome", "preco_custo", "preco_venda", "estoque", "status"]
    ws = _obter_worksheet(ABA_PRODUTOS, headers)
    valores = _ler_aba(ABA_PRODUTOS, headers, forcar=True)
    if len(valores) <= 1:
        return "⚠️ CATÁLOGO VAZIO."

    cab = valores[0]
    c_cod = _idx_coluna(cab, ["codigo", "cod"], 0)
    c_nome = _idx_coluna(cab, ["nome", "produto"], 1)
    c_est = _idx_coluna(cab, ["estoque", "qtd", "quantidade"], 4)
    c_status = _idx_coluna(cab, ["status"], 5)

    termo = produto_ou_cod.strip().upper()
    for idx_linha, linha in enumerate(valores[1:], start=2):
        cod = linha[c_cod].strip().upper() if len(linha) > c_cod else ""
        nome = linha[c_nome].strip().upper() if len(linha) > c_nome else ""
        if termo == cod or termo in nome:
            atual = _parse_int(linha[c_est] if len(linha) > c_est else 0)
            novo = max(0, atual + int(qtd))
            ws.update_cell(idx_linha, c_est + 1, novo)
            if len(cab) > c_status:
                ws.update_cell(idx_linha, c_status + 1, "DISPONIVEL" if novo > 0 else "SEM_ESTOQUE")
            invalidar_cache(ABA_PRODUTOS)
            if registrar_caixa and valor > 0:
                registrar_movimentacao("COMPRA", f"REPOSIÇÃO {nome}", qtd, valor, "SAÍDA", "REPOSIÇÃO DE ESTOQUE")
            return f"✅ ENTRADA REGISTRADA: [{cod}] {nome} → {novo} UN."

    return f"⚠️ PRODUTO '{termo}' NÃO ENCONTRADO."


# --- Caixa / Movimentações ---

def registrar_movimentacao(
    tipo: str,
    descricao: str,
    qtd: int,
    valor: float,
    pagamento: str,
    categoria: str,
) -> str:
    headers = ["data", "tipo", "descricao", "qtd", "valor", "pagamento", "categoria"]
    ws = _obter_worksheet(ABA_MOVIMENTACOES, headers)
    hoje = _hoje_str()
    tipo_up = tipo.strip().upper()
    desc_up = descricao.strip().upper()
    pag_up = pagamento.strip().upper()
    cat_up = categoria.strip().upper()

    ws.append_row(
        [hoje, tipo_up, desc_up, int(qtd), round(float(valor), 2), pag_up, cat_up],
        value_input_option="USER_ENTERED",
    )
    invalidar_cache(ABA_MOVIMENTACOES)

    if tipo_up == "VENDA" and qtd > 0:
        _baixar_estoque_produto_se_existir(desc_up, int(qtd))

    sinal = "+" if tipo_up == "VENDA" else "-"
    return (
        f"✅ {tipo_up} REGISTRADA ({hoje})\n"
        f"• ITEM: {desc_up}\n"
        f"• QTD: {qtd} | VALOR: {sinal}R$ {float(valor):.2f}\n"
        f"• PAGAMENTO: {pag_up} | CAT.: {cat_up}"
    )


def _baixar_estoque_produto_se_existir(nome_produto: str, qtd: int) -> None:
    headers = ["codigo", "nome", "preco_custo", "preco_venda", "estoque", "status"]
    ws = _obter_worksheet(ABA_PRODUTOS, headers)
    valores = _ler_aba(ABA_PRODUTOS, headers, forcar=True)
    if len(valores) <= 1:
        return
    cab = valores[0]
    c_nome = _idx_coluna(cab, ["nome", "produto"], 1)
    c_est = _idx_coluna(cab, ["estoque", "qtd", "quantidade"], 4)
    c_status = _idx_coluna(cab, ["status"], 5)

    for idx_linha, linha in enumerate(valores[1:], start=2):
        nome = linha[c_nome].strip().upper() if len(linha) > c_nome else ""
        if nome == nome_produto.strip().upper():
            atual = _parse_int(linha[c_est] if len(linha) > c_est else 0)
            novo = max(0, atual - int(qtd))
            ws.update_cell(idx_linha, c_est + 1, novo)
            if len(cab) > c_status:
                ws.update_cell(idx_linha, c_status + 1, "DISPONIVEL" if novo > 0 else "SEM_ESTOQUE")
            invalidar_cache(ABA_PRODUTOS)
            return


def saldo_do_dia() -> str:
    headers = ["data", "tipo", "descricao", "qtd", "valor", "pagamento", "categoria"]
    valores = _ler_aba(ABA_MOVIMENTACOES, headers)
    hoje = _hoje_str()
    entradas = 0.0
    saidas = 0.0
    for linha in valores[1:]:
        dt = linha[0].strip() if len(linha) > 0 else ""
        if dt != hoje:
            continue
        tipo = linha[1].strip().upper() if len(linha) > 1 else ""
        val = _parse_float(linha[4] if len(linha) > 4 else 0.0)
        if tipo in ("VENDA", "ENTRADA", "LOCACAO"):
            entradas += val
        else:
            saidas += val
    saldo = entradas - saidas
    return (
        f"💵 SALDO DO DIA ({hoje})\n"
        f"• ENTRADAS: R$ {entradas:.2f}\n"
        f"• SAÍDAS: R$ {saidas:.2f}\n"
        f"• SALDO LÍQUIDO: R$ {saldo:.2f}"
    )


def prestacao_contas_saidas(apenas_mes_atual: bool = True) -> str:
    headers = ["data", "tipo", "descricao", "qtd", "valor", "pagamento", "categoria"]
    valores = _ler_aba(ABA_MOVIMENTACOES, headers)
    prefixo_mes = date.today().strftime("%Y-%m")
    total = 0.0
    linhas_out: list[str] = []

    for linha in valores[1:]:
        dt = linha[0].strip() if len(linha) > 0 else ""
        if apenas_mes_atual and not dt.startswith(prefixo_mes):
            continue
        tipo = linha[1].strip().upper() if len(linha) > 1 else ""
        if tipo not in ("COMPRA", "DESPESA", "SAIDA", "SAÍDA"):
            continue
        desc = linha[2].strip() if len(linha) > 2 else "-"
        val = _parse_float(linha[4] if len(linha) > 4 else 0.0)
        cat = linha[6].strip() if len(linha) > 6 else "OUTROS"
        total += val
        linhas_out.append(f"• {dt} | {desc} [{cat}] — R$ {val:.2f}")

    cab = f"🧾 PRESTAÇÃO DE CONTAS — SAÍDAS ({prefixo_mes if apenas_mes_atual else 'GERAL'})\n"
    if not linhas_out:
        return cab + "Nenhuma saída registrada no período."
    return cab + "\n".join(linhas_out[-20:]) + f"\n\nTOTAL DE SAÍDAS: R$ {total:.2f}"


def resumo_hoje() -> str:
    headers = ["data", "tipo", "descricao", "qtd", "valor", "pagamento", "categoria"]
    valores = _ler_aba(ABA_MOVIMENTACOES, headers)
    hoje = _hoje_str()
    qtd_mov = 0
    entradas = 0.0
    saidas = 0.0
    for linha in valores[1:]:
        if (linha[0].strip() if len(linha) > 0 else "") != hoje:
            continue
        qtd_mov += 1
        tipo = linha[1].strip().upper() if len(linha) > 1 else ""
        val = _parse_float(linha[4] if len(linha) > 4 else 0.0)
        if tipo in ("VENDA", "ENTRADA", "LOCACAO"):
            entradas += val
        else:
            saidas += val
    return (
        f"📅 RESUMO DE HOJE ({hoje})\n"
        f"• MOVIMENTAÇÕES: {qtd_mov}\n"
        f"• ENTRADAS: R$ {entradas:.2f}\n"
        f"• SAÍDAS: R$ {saidas:.2f}\n"
        f"• RESULTADO: R$ {entradas - saidas:.2f}"
    )


def fechamento_mensal() -> str:
    headers = ["data", "tipo", "descricao", "qtd", "valor", "pagamento", "categoria"]
    valores = _ler_aba(ABA_MOVIMENTACOES, headers)
    mes = date.today().strftime("%Y-%m")
    entradas = 0.0
    saidas = 0.0
    qtd_mov = 0
    for linha in valores[1:]:
        dt = linha[0].strip() if len(linha) > 0 else ""
        if not dt.startswith(mes):
            continue
        qtd_mov += 1
        tipo = linha[1].strip().upper() if len(linha) > 1 else ""
        val = _parse_float(linha[4] if len(linha) > 4 else 0.0)
        if tipo in ("VENDA", "ENTRADA", "LOCACAO"):
            entradas += val
        else:
            saidas += val
    return (
        f"📆 FECHAMENTO MENSAL ({mes})\n"
        f"• LANÇAMENTOS: {qtd_mov}\n"
        f"• ENTRADAS: R$ {entradas:.2f}\n"
        f"• SAÍDAS: R$ {saidas:.2f}\n"
        f"• SALDO: R$ {entradas - saidas:.2f}"
    )


def exportar_movimentacoes_csv() -> bytes:
    headers = ["data", "tipo", "descricao", "qtd", "valor", "pagamento", "categoria"]
    valores = _ler_aba(ABA_MOVIMENTACOES, headers)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    for linha in valores or [headers]:
        writer.writerow(linha)
    return buf.getvalue().encode("utf-8-sig")


# --- Livros & Locação ---

def listar_livros(apenas_disponiveis: bool = False) -> list[dict[str, Any]]:
    headers = ["codigo", "titulo", "autor", "taxa_padrao", "estoque", "status"]
    valores = _ler_aba(ABA_LIVROS, headers)
    if len(valores) <= 1:
        return []

    cab = valores[0]
    c_cod = _idx_coluna(cab, ["codigo", "cod"], 0)
    c_tit = _idx_coluna(cab, ["titulo", "nome"], 1)
    c_aut = _idx_coluna(cab, ["autor"], 2)
    c_taxa = _idx_coluna(cab, ["taxa_padrao", "taxa"], 3)
    c_est = _idx_coluna(cab, ["estoque", "qtd", "quantidade"], 4)
    c_st = _idx_coluna(cab, ["status"], 5)

    livros: list[dict[str, Any]] = []
    for idx_linha, linha in enumerate(valores[1:], start=2):
        cod = linha[c_cod].strip().upper() if len(linha) > c_cod else ""
        tit = linha[c_tit].strip().upper() if len(linha) > c_tit else ""
        if not cod and not tit:
            continue
        aut = linha[c_aut].strip().upper() if len(linha) > c_aut else ""
        taxa = _parse_float(linha[c_taxa] if len(linha) > c_taxa else 0.0)
        est = _parse_int(linha[c_est] if len(linha) > c_est else 1)
        st = (linha[c_st].strip().upper() if len(linha) > c_st else "") or (
            "DISPONIVEL" if est > 0 else "SEM_ESTOQUE"
        )

        if apenas_disponiveis and (est <= 0 or st == "ALUGADO"):
            continue

        livros.append({
            "linha": idx_linha,
            "codigo": cod or f"L{idx_linha - 1:03d}",
            "titulo": tit or "SEM TÍTULO",
            "autor": aut,
            "taxa_padrao": taxa,
            "estoque": est,
            "status": st,
        })
    return livros


def add_livro(titulo: str, autor: str, taxa_padrao: float, codigo: str = "") -> str:
    headers = ["codigo", "titulo", "autor", "taxa_padrao", "estoque", "status"]
    ws = _obter_worksheet(ABA_LIVROS, headers)
    existentes = _ler_aba(ABA_LIVROS, headers, forcar=True)
    cod = codigo.strip().upper() or f"L{len(existentes):03d}"
    tit = titulo.strip().upper()
    aut = autor.strip().upper()
    ws.append_row([cod, tit, aut, round(float(taxa_padrao), 2), 1, "DISPONIVEL"], value_input_option="USER_ENTERED")
    invalidar_cache(ABA_LIVROS)
    return f"✅ LIVRO CADASTRADO: [{cod}] {tit} — TAXA: R$ {float(taxa_padrao):.2f}"


def ajustar_estoque_livro(codigo: str, quantidade: int, modo: str = "set") -> str:
    """Ajusta o estoque de um livro ('set' define valor exato; 'delta' soma/subtrai)."""
    headers = ["codigo", "titulo", "autor", "taxa_padrao", "estoque", "status"]
    ws = _obter_worksheet(ABA_LIVROS, headers)
    valores = _ler_aba(ABA_LIVROS, headers, forcar=True)
    if len(valores) <= 1:
        return "⚠️ NENHUM LIVRO CADASTRADO."

    cab = valores[0]
    c_cod = _idx_coluna(cab, ["codigo", "cod"], 0)
    c_tit = _idx_coluna(cab, ["titulo", "nome"], 1)
    c_est = _idx_coluna(cab, ["estoque", "qtd", "quantidade"], 4)
    c_st = _idx_coluna(cab, ["status"], 5)

    termo = codigo.strip().upper()
    for idx_linha, linha in enumerate(valores[1:], start=2):
        cod = linha[c_cod].strip().upper() if len(linha) > c_cod else ""
        tit = linha[c_tit].strip().upper() if len(linha) > c_tit else ""
        if termo == cod or termo == tit:
            atual = _parse_int(linha[c_est] if len(linha) > c_est else 0)
            if modo == "delta":
                novo = max(0, atual + int(quantidade))
            else:
                novo = max(0, int(quantidade))
            novo_status = "DISPONIVEL" if novo > 0 else "SEM_ESTOQUE"
            ws.update_cell(idx_linha, c_est + 1, novo)
            if len(cab) > c_st:
                ws.update_cell(idx_linha, c_st + 1, novo_status)
            invalidar_cache(ABA_LIVROS)
            return f"✅ ESTOQUE DO LIVRO [{cod or tit}] {tit}: {atual} → {novo} UN. ({novo_status})"

    return f"⚠️ LIVRO '{termo}' NÃO ENCONTRADO."


def registrar_emprestimo(
    codigo_ou_titulo: str,
    cliente: str,
    dias: int,
    taxa: float,
    forma_pagamento: str,
    status_pagamento: str,
) -> str:
    headers_loc = [
        "id_locacao", "codigo_livro", "titulo_livro", "cliente",
        "data_emprestimo", "data_prevista", "data_devolucao",
        "taxa_cobrada", "forma_pagamento", "status_pagamento", "status_locacao",
    ]
    ws_loc = _obter_worksheet(ABA_LOCACOES, headers_loc)
    locacoes = _ler_aba(ABA_LOCACOES, headers_loc, forcar=True)

    livros = listar_livros(apenas_disponiveis=False)
    termo = codigo_ou_titulo.strip().upper()
    livro = next((l for l in livros if l["codigo"] == termo or l["titulo"] == termo), None)
    cod_livro = livro["codigo"] if livro else termo
    tit_livro = livro["titulo"] if livro else termo

    hoje = date.today()
    prevista = hoje + timedelta(days=max(1, int(dias)))
    id_loc = f"LOC{len(locacoes):04d}"

    ws_loc.append_row(
        [
            id_loc,
            cod_livro,
            tit_livro,
            cliente.strip().upper(),
            hoje.strftime("%Y-%m-%d"),
            prevista.strftime("%Y-%m-%d"),
            "",
            round(float(taxa), 2),
            forma_pagamento.strip().upper(),
            status_pagamento.strip().upper(),
            "ABERTA",
        ],
        value_input_option="USER_ENTERED",
    )
    invalidar_cache(ABA_LOCACOES)

    if livro:
        novo_est = max(0, livro["estoque"] - 1)
        ajustar_estoque_livro(cod_livro, novo_est, "set")

    if status_pagamento.strip().upper() == "PAGO" and taxa > 0:
        registrar_movimentacao("LOCACAO", f"LOCAÇÃO {tit_livro} ({cliente.strip().upper()})", 1, taxa, forma_pagamento, "LOCACAO")

    return (
        f"📖 EMPRÉSTIMO REGISTRADO [{id_loc}]\n"
        f"• LIVRO: [{cod_livro}] {tit_livro}\n"
        f"• CLIENTE: {cliente.strip().upper()}\n"
        f"• DEVOLUÇÃO PREVISTA: {prevista.strftime('%d/%m/%Y')}\n"
        f"• TAXA: R$ {float(taxa):.2f} ({status_pagamento.upper()})"
    )


def obter_locacoes_abertas() -> list[dict[str, Any]]:
    headers_loc = [
        "id_locacao", "codigo_livro", "titulo_livro", "cliente",
        "data_emprestimo", "data_prevista", "data_devolucao",
        "taxa_cobrada", "forma_pagamento", "status_pagamento", "status_locacao",
    ]
    valores = _ler_aba(ABA_LOCACOES, headers_loc)
    if len(valores) <= 1:
        return []

    hoje = date.today()
    abertas: list[dict[str, Any]] = []
    for linha in valores[1:]:
        status_loc = (linha[10].strip().upper() if len(linha) > 10 else "ABERTA")
        if status_loc != "ABERTA":
            continue
        prev = _parse_data(linha[5] if len(linha) > 5 else "")
        atrasado = bool(prev and hoje > prev)
        abertas.append({
            "id_locacao": linha[0].strip() if len(linha) > 0 else "",
            "codigo_livro": linha[1].strip() if len(linha) > 1 else "",
            "titulo_livro": linha[2].strip() if len(linha) > 2 else "",
            "cliente": linha[3].strip() if len(linha) > 3 else "",
            "data_prevista": linha[5].strip() if len(linha) > 5 else "",
            "taxa_cobrada": _parse_float(linha[7] if len(linha) > 7 else 0.0),
            "forma_pagamento": linha[8].strip() if len(linha) > 8 else "",
            "status_pagamento": (linha[9].strip().upper() if len(linha) > 9 else "PENDENTE"),
            "atrasado": atrasado,
        })
    return abertas


def listar_locacoes_ativas() -> str:
    abertas = obter_locacoes_abertas()
    if not abertas:
        return "📚 NENHUMA LOCAÇÃO ABERTA NO MOMENTO."
    linhas = [f"📖 LOCAÇÕES ATIVAS ({len(abertas)})"]
    for l in abertas:
        marc = "⏰ ATRASADO" if l["atrasado"] else "📖 NO PRAZO"
        linhas.append(
            f"• [{l['id_locacao']}] {l['titulo_livro']} — {l['cliente']} "
            f"(Prev.: {l['data_prevista']} | {l['status_pagamento']} | {marc})"
        )
    return "\n".join(linhas)


def registrar_devolucao(alvo: str, forma_pagamento: str = "PIX", quitar_pendente: bool = False) -> str:
    headers_loc = [
        "id_locacao", "codigo_livro", "titulo_livro", "cliente",
        "data_emprestimo", "data_prevista", "data_devolucao",
        "taxa_cobrada", "forma_pagamento", "status_pagamento", "status_locacao",
    ]
    ws_loc = _obter_worksheet(ABA_LOCACOES, headers_loc)
    valores = _ler_aba(ABA_LOCACOES, headers_loc, forcar=True)
    if len(valores) <= 1:
        return "⚠️ NENHUMA LOCAÇÃO ENCONTRADA."

    termo = alvo.strip().upper()
    hoje = date.today()

    for idx_linha, linha in enumerate(valores[1:], start=2):
        id_loc = linha[0].strip().upper() if len(linha) > 0 else ""
        cod_liv = linha[1].strip().upper() if len(linha) > 1 else ""
        tit_liv = linha[2].strip().upper() if len(linha) > 2 else ""
        status_loc = linha[10].strip().upper() if len(linha) > 10 else "ABERTA"

        if status_loc != "ABERTA":
            continue
        if termo not in (id_loc, cod_liv, tit_liv):
            continue

        cliente = linha[3].strip().upper() if len(linha) > 3 else ""
        prev = _parse_data(linha[5] if len(linha) > 5 else "")
        dias_atraso = max(0, (hoje - prev).days) if prev else 0
        multa = dias_atraso * MULTA_DIA_PADRAO
        taxa = _parse_float(linha[7] if len(linha) > 7 else 0.0)
        status_pag = linha[9].strip().upper() if len(linha) > 9 else "PENDENTE"

        valor_cobrar = multa + (taxa if (quitar_pendente and status_pag == "PENDENTE") else 0.0)
        novo_status_pag = "PAGO" if (status_pag == "PAGO" or quitar_pendente or valor_cobrar == 0.0) else status_pag

        ws_loc.update_cell(idx_linha, 7, hoje.strftime("%Y-%m-%d"))
        ws_loc.update_cell(idx_linha, 9, forma_pagamento.strip().upper())
        ws_loc.update_cell(idx_linha, 10, novo_status_pag)
        ws_loc.update_cell(idx_linha, 11, "DEVOLVIDA")
        invalidar_cache(ABA_LOCACOES)

        if cod_liv:
            ajustar_estoque_livro(cod_liv, 1, "delta")

        if valor_cobrar > 0:
            registrar_movimentacao(
                "LOCACAO",
                f"DEVOLUÇÃO {tit_liv} ({cliente}) - MULTA/TAXA",
                1,
                valor_cobrar,
                forma_pagamento,
                "LOCACAO",
            )

        return (
            f"✅ DEVOLUÇÃO REGISTRADA [{id_loc}]\n"
            f"• LIVRO: {tit_liv}\n"
            f"• ATRASO: {dias_atraso} dia(s) | MULTA: R$ {multa:.2f}\n"
            f"• COBRADO NO RETORNO: R$ {valor_cobrar:.2f} ({novo_status_pag})"
        )

    return f"⚠️ LOCAÇÃO ABERTA '{termo}' NÃO ENCONTRADA."