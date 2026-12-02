from typing import List, Dict, Any, Optional
import pandas as pd
import unicodedata
from services.cvm import (
    carregar_historico_fundo,
    carregar_fundos_elegiveis_por_cotistas,
    calcular_variacao_periodo,
    filtrar_periodo
)

from services.nome_fundo import carregar_depara_fundos
from services.janelas_cotas import carregar_janela_cotas, meses_de_cotas
from services.volatilidade import calcular_volatilidade_periodo
from utils.formatadores import formatar_cnpj
from utils.validacoes import PERIODOS_PADRAO, gerar_periodos_padrao, obter_ultimo_mes_completo


PESOS_RANKING_PADRAO = {
    "12m": 0.10,
    "24m": 0.15,
    "36m": 0.50,
    "48m": 0.15,
    "60m": 0.10,
}

COLUNA_CLASSE = "Classificacao"

CATEGORIAS_RANKING = {
    "acoes": "Ações",
    "multimercado": "Multimercado",
}


def _normalizar_texto(texto: Any) -> str:
    """Remove acentuação e normaliza para minúsculas, para comparação de texto."""
    if not isinstance(texto, str):
        return ""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ASCII", "ignore").decode("ASCII")
    return sem_acento.strip().lower()


def _filtrar_por_categoria(cadastro: pd.DataFrame, categoria: Optional[str]) -> pd.DataFrame:
    """Filtra o cadastro de fundos pela classificação CVM (ações/multimercado/todos)."""
    categoria = (categoria or "todos").strip().lower()
    if categoria == "todos":
        return cadastro

    valor_esperado = CATEGORIAS_RANKING.get(categoria)
    if valor_esperado is None:
        raise ValueError(
            "Categoria inválida. Use 'acoes', 'multimercado' ou 'todos'."
        )

    if COLUNA_CLASSE not in cadastro.columns:
        raise ValueError(
            f"Coluna '{COLUNA_CLASSE}' não encontrada nos dados de cadastro; "
            "não é possível filtrar por categoria."
        )

    valor_normalizado = _normalizar_texto(valor_esperado)
    return cadastro[
        cadastro[COLUNA_CLASSE].apply(_normalizar_texto) == valor_normalizado
    ]

def _periodos_ranking(data_referencia: Optional[str] = None) -> Dict[str, Dict[str, str]]:
    """Mapeia os períodos padrão para as chaves usadas pelo ranking."""
    return {
        f"{indice * 12}m": periodo
        for indice, periodo in enumerate(gerar_periodos_padrao(data_referencia), start=1)
    }


def _rentabilidade_da_janela(cotas):
    if len(cotas) < 2:
        return None
    return (float(cotas["VL_QUOTA"].iloc[-1]) / float(cotas["VL_QUOTA"].iloc[0]) - 1) * 100


def _retornos_periodo_padrao(periodo):
    if periodo.get("tipo") != "padrao":
        return None
    for padrao in PERIODOS_PADRAO:
        quantidade = padrao["dias_uteis"]
        if periodo.get("dias_uteis") == quantidade or periodo.get("label") == f'{padrao["nome"]} ({quantidade} du)':
            return quantidade
    return None


def gerar_ranking_fundos(
    pesos: Optional[Dict[str, float]] = None,
    top_n: Optional[int] = 10,
    fundos: Optional[pd.DataFrame] = None,
    data_referencia: Optional[str] = None,
    categoria: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Gera o ranking de fundos pela média ponderada de rentabilidades.

    Fundos sem histórico completo para *todos* os cinco períodos são
    excluídos. Antes dos cálculos, considera somente CNPJs únicos com mais
    de 10 cotistas no último mês completo, e opcionalmente filtra por
    categoria ANBIMA ('acoes', 'multimercado' ou 'todos').
    """
    if fundos is None:
        fundos = carregar_depara_fundos()

    if top_n <= 0:
        return []
    if fundos.empty:
        return []

    pesos = PESOS_RANKING_PADRAO if pesos is None else pesos
    chaves_esperadas = set(PESOS_RANKING_PADRAO)
    if set(pesos) != chaves_esperadas:
        raise ValueError("Os pesos devem conter exatamente: 12m, 24m, 36m, 48m e 60m")
    if any(peso < 0 for peso in pesos.values()):
        raise ValueError("Os pesos não podem ser negativos")
    if abs(sum(pesos.values()) - 1) > 1e-9:
        raise ValueError("A soma dos pesos deve ser igual a 1")

    periodos = _periodos_ranking(data_referencia)

    colunas_cadastro = ["CNPJ_FUNDO", "DENOM_SOCIAL"]
    if COLUNA_CLASSE in fundos.columns:
        colunas_cadastro.append(COLUNA_CLASSE)

    cadastro = (
        fundos[colunas_cadastro]
        .dropna(subset=["CNPJ_FUNDO", "DENOM_SOCIAL"])
        .drop_duplicates("CNPJ_FUNDO")
    )

    cadastro = _filtrar_por_categoria(cadastro, categoria)
    if cadastro.empty:
        return []

    ano_elegibilidade, mes_elegibilidade = map(int, obter_ultimo_mes_completo().split("-"))
    elegiveis = carregar_fundos_elegiveis_por_cotistas(
        ano_elegibilidade, mes_elegibilidade
    )
    cadastro = cadastro[cadastro["CNPJ_FUNDO"].isin(elegiveis["CNPJ_FUNDO"])]
    if cadastro.empty:
        return []
    
    alvos = {periodo["dias_uteis"]: chave for chave, periodo in periodos.items()}
    max_retornos = max(alvos)
    pendentes = set(cadastro["CNPJ_FUNDO"])
    contagens = {}
    cotas_por_fundo = {}
    # A posição zero é a cota final. Guarde apenas ela e as cotas iniciais.
    posicoes = {0, *alvos}
    for mes in meses_de_cotas(pendentes, periodos["60m"]["data_final"]):
        cnpjs = mes["CNPJ_FUNDO"]
        indices = mes.groupby("CNPJ_FUNDO", sort=False).cumcount() + cnpjs.map(contagens).fillna(0)
        linhas = mes.loc[indices.isin(posicoes), ["CNPJ_FUNDO", "VL_QUOTA"]].assign(indice=indices)
        for cnpj, cota, indice in linhas.itertuples(index=False, name=None):
            cotas_por_fundo.setdefault(cnpj, {})[indice] = float(cota)
            if indice == max_retornos:
                pendentes.remove(cnpj)
        if not pendentes:
            break
        for cnpj, quantidade in cnpjs.value_counts().items():
            contagens[cnpj] = contagens.get(cnpj, 0) + quantidade

    resultados = []
    nomes_por_cnpj = cadastro.set_index("CNPJ_FUNDO")["DENOM_SOCIAL"]
    # Classificação ANBIMA por CNPJ, quando disponível — usada para o campo
    # "tipo" no ranking (útil, por exemplo, na exportação para Excel).
    tipos_por_cnpj = (
        cadastro.set_index("CNPJ_FUNDO")[COLUNA_CLASSE]
        if COLUNA_CLASSE in cadastro.columns
        else None
    )
    for cnpj, cotas in cotas_por_fundo.items():
        if max_retornos not in cotas:
            continue

        registro = {"nome": nomes_por_cnpj.get(cnpj, cnpj), "cnpj": cnpj}
        if tipos_por_cnpj is not None:
            registro["tipo"] = tipos_por_cnpj.get(cnpj, "")
        nota = 0.0
        for quantidade, chave in alvos.items():
            rentabilidade = (cotas[0] / cotas[quantidade] - 1) * 100
            registro[f"rentabilidade_{chave}"] = float(round(rentabilidade, 2))
            nota += (rentabilidade / 100) * pesos[chave]

        registro["_nota_ordenacao"] = float(nota)
        registro["nota_final"] = float(round(nota, 2))
        resultados.append(registro)

    resultados.sort(key=lambda registro: registro["_nota_ordenacao"], reverse=True)
    for registro in resultados:
        registro.pop("_nota_ordenacao")
    return resultados[:top_n]


def calcular_volatilidade_ranking_fundo(
    cnpj: str,
    data_referencia: Optional[str] = None,
) -> Dict[str, Any]:
    """Calcula a volatilidade nas mesmas janelas de cotas do ranking."""
    cnpj_formatado = formatar_cnpj(cnpj)
    periodos = _periodos_ranking(data_referencia)
    maior = periodos["60m"]
    df = carregar_janela_cotas([cnpj_formatado], maior["data_final"], maior["dias_uteis"])


    resultado: Dict[str, Any] = {"cnpj": cnpj_formatado}
    for chave, periodo in periodos.items():
        df_periodo = df.tail(periodo["dias_uteis"] + 1)
        resultado[f"volatilidade_{chave}"] = calcular_volatilidade_periodo(df_periodo)

    return resultado


def processar_variacao_fundo(
    cnpj: str,
    data_inicial: str,
    data_final: str
) -> Dict[str, Any]:
    """
    Processa o cálculo de variação (e volatilidade) para um único fundo.
    """
    cnpj_formatado = formatar_cnpj(cnpj)

    df = carregar_historico_fundo(
        cnpj_formatado,
        data_inicial,
        data_final
    )

    variacao = calcular_variacao_periodo(df)
    volatilidade = calcular_volatilidade_periodo(df)

    return {
        "cnpj": cnpj_formatado,
        "data_inicial": data_inicial,
        "data_final": data_final,
        "variacao_percentual": round(variacao, 2),
        "volatilidade_percentual": volatilidade
    }


def processar_comparacao_fundos(
    fundos: List[Dict[str, str]],
    periodos: List[Dict[str, str]]
) -> Dict[str, Any]:
    """
    Processa a comparação de múltiplos fundos em múltiplos períodos.

    Suporta dois tipos de períodos:
    - normal: Períodos com data inicial e final definidas
    - desde_inicio: Período especial que busca desde a primeira cota do fundo
    """
    # Separa períodos normais do período "Desde o Início"
    periodos_normais = [
        p for p in periodos
        if p.get("tipo") != "desde_inicio" and _retornos_periodo_padrao(p) is None
    ]
    periodos_inicio = [p for p in periodos if p.get("tipo") == "desde_inicio"]

    # Define o intervalo geral para otimizar downloads (apenas períodos normais)
    data_inicial_geral = None
    data_final_geral = None

    if periodos_normais:
        data_inicial_geral = min(p["data_inicial"] for p in periodos_normais)
        data_final_geral = max(p["data_final"] for p in periodos_normais)

    if periodos_inicio:
        # Se tem "Desde o Início", usa a maior data final
        data_final_inicio = max(p["data_final"] for p in periodos_inicio)
        if data_final_geral:
            data_final_geral = max(data_final_geral, data_final_inicio)
        else:
            data_final_geral = data_final_inicio

    resultado_fundos = []

    for fundo in fundos:
        cnpj = fundo.get("cnpj")
        nome = fundo.get("nome", cnpj)
        id_subclasse = fundo.get("id_subclasse")

        if not cnpj:
            continue

        cnpj_formatado = formatar_cnpj(cnpj)

        variacoes = []
        janelas_por_data = {}
        for periodo in periodos:
            retornos = _retornos_periodo_padrao(periodo)
            if retornos is not None:
                fim = periodo["data_final"]
                janelas_por_data[fim] = max(retornos, janelas_por_data.get(fim, 0))
        cotas_por_data = {
            fim: carregar_janela_cotas([cnpj_formatado], fim, retornos, {cnpj_formatado: id_subclasse})
            for fim, retornos in janelas_por_data.items()
        }

        if periodos_normais and data_inicial_geral:
            print(f"\n[INFO] Processando períodos normais para {nome}")

            # Carrega dados uma única vez para o intervalo geral
            df = carregar_historico_fundo(
                cnpj_formatado,
                data_inicial_geral,
                data_final_geral,
                id_subclasse=id_subclasse,
            )

        for periodo in periodos:
            if periodo.get("tipo") == "desde_inicio":
                continue
            retornos = _retornos_periodo_padrao(periodo)
            if retornos is not None:
                cotas = cotas_por_data[periodo["data_final"]].tail(retornos + 1)
                rentabilidade = _rentabilidade_da_janela(cotas)
                variacoes.append({
                    "data_inicial": None if cotas.empty else cotas["DT_COMPTC"].iloc[0].strftime("%Y-%m-%d"),
                    "data_final": None if cotas.empty else cotas["DT_COMPTC"].iloc[-1].strftime("%Y-%m-%d"),
                    "label": periodo.get("label", ""),
                    "variacao_percentual": None if rentabilidade is None else round(rentabilidade, 2),
                    "volatilidade_percentual": calcular_volatilidade_periodo(cotas) if len(cotas) >= 3 else None,
                    "qtd_retornos": max(len(cotas) - 1, 0),
                    "tipo": "padrao",
                })
            else:
                df_periodo = filtrar_periodo(
                    df,
                    periodo["data_inicial"],
                    periodo["data_final"]
                )

                variacao = calcular_variacao_periodo(df_periodo)
                volatilidade = calcular_volatilidade_periodo(df_periodo)

                variacoes.append({
                    "data_inicial": periodo["data_inicial"],
                    "data_final": periodo["data_final"],
                    "label": periodo.get("label", ""),
                    "variacao_percentual": round(variacao, 2),
                    "volatilidade_percentual": volatilidade,
                    "tipo": "normal"
                })

        # ==========================================
        # Processa período "Desde o Início"
        # ==========================================
        for periodo in periodos_inicio:
            print(f"\n[INFO] Calculando 'Desde o Início' para {nome}")

            # Carrega histórico completo do fundo
            df_completo = carregar_historico_fundo(
                cnpj_formatado,
                periodo["data_inicial"],  # "0000-01-01"
                periodo["data_final"],
                id_subclasse=id_subclasse,
            )

            if not df_completo.empty:
                # Filtra até a data final
                data_primeira_cota = df_completo["DT_COMPTC"].min()

                df_periodo = filtrar_periodo(
                    df_completo,
                    data_primeira_cota.strftime("%Y-%m-%d"),
                    periodo["data_final"]
                )

                # IMPORTANTE: a variação e a volatilidade usam df_periodo, que contém
                # o VL_QUOTA em float64 bruto (sem nenhum arredondamento). O único
                # arredondamento que existe é na exibição (print/JSON), nunca na conta.
                variacao = calcular_variacao_periodo(df_periodo)
                volatilidade = calcular_volatilidade_periodo(df_periodo)

                # Calcula informações adicionais
                primeira_data = df_completo["DT_COMPTC"].min()
                ultima_data = df_completo["DT_COMPTC"].max()
                dias_totais = (pd.to_datetime(periodo["data_final"]) - primeira_data).days

                # Valor BRUTO da cota na primeira e na última data (float64 completo,
                # sem arredondamento) — usado só para exibição/depuração.
                valor_primeira_cota = df_completo.loc[
                    df_completo["DT_COMPTC"] == primeira_data, "VL_QUOTA"
                ].iloc[0]
                valor_ultima_cota = df_completo.loc[
                    df_completo["DT_COMPTC"] == ultima_data, "VL_QUOTA"
                ].iloc[0]

                # Print com precisão total (12 casas decimais), para bater exatamente
                # com o valor usado no cálculo de variação/volatilidade.
                print(f"  [OK] Primeira cota: {primeira_data.strftime('%d/%m/%Y')} -> R$ {valor_primeira_cota:.12f}")
                print(f"  [OK] Última cota: {ultima_data.strftime('%d/%m/%Y')} -> R$ {valor_ultima_cota:.12f}")
                print(f"  [OK] Dias totais: {dias_totais}")
                print(f"  [OK] Variação: {variacao:.2f}%")
                print(f"  [OK] Volatilidade: {volatilidade:.2f}%")

                variacoes.append({
                    "data_inicial": primeira_data.strftime("%Y-%m-%d"),
                    "data_final": periodo["data_final"],
                    "label": "Desde o Início",
                    "variacao_percentual": round(variacao, 2),
                    "volatilidade_percentual": volatilidade,
                    "tipo": "desde_inicio",
                    "primeira_data": primeira_data.strftime("%d/%m/%Y"),
                    # Valores brutos, sem arredondamento, para auditoria/depuração
                    "valor_primeira_cota": float(valor_primeira_cota),
                    "valor_ultima_cota": float(valor_ultima_cota),
                    "dias_totais": dias_totais
                })
            else:
                print(f"  [ERRO] Dados não encontrados para {nome}")
                variacoes.append({
                    "data_inicial": None,
                    "data_final": periodo["data_final"],
                    "label": "Desde o Início",
                    "variacao_percentual": 0,
                    "volatilidade_percentual": 0,
                    "tipo": "desde_inicio",
                    "erro": "Dados não encontrados"
                })

        resultado_fundos.append({
            "cnpj": cnpj_formatado,
            "nome": nome,
            "id_subclasse": id_subclasse,
            "variacoes": variacoes
        })
    return {
        "periodos": [p for p in periodos if p.get("tipo") != "desde_inicio"] + periodos_inicio,
        "fundos": resultado_fundos
    }
