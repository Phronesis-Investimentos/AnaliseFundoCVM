import pandas as pd
import numpy as np

from services.cvm import carregar_dataframe_mes_completo, filtrar_por_subclasse
from utils.validacoes import PERIODOS_PADRAO, obter_data_referencia


def meses_de_cotas(cnpjs, referencia, subclasses=None):
    """Entrega cotas válidas em ordem decrescente, um mês por vez."""
    limite = pd.Timestamp(obter_data_referencia()).normalize()
    fim = min(pd.Timestamp(referencia).normalize(), limite) if referencia else limite
    # Limite comum para que uma janela curta use a mesma série em todas as telas.
    maior_janela = max(p["dias_uteis"] for p in PERIODOS_PADRAO)
    inicio = fim - pd.DateOffset(months=(maior_janela + 18) // 19 + 1)
    for mes in reversed(pd.period_range(inicio, fim, freq="M")):
        if not cnpjs:
            break
        try:
            base = carregar_dataframe_mes_completo(mes.year, mes.month)
        except (OSError, ValueError) as erro:
            print(f"Erro ao carregar cotas de {mes}: {erro}")
            continue
        cotas = base.loc[base["CNPJ_FUNDO"].isin(cnpjs)].copy()
        if cotas.empty:
            continue
        if subclasses:
            cotas = pd.concat([
                filtrar_por_subclasse(grupo, subclasses.get(cnpj))
                for cnpj, grupo in cotas.groupby("CNPJ_FUNDO", sort=False)
            ])
        cotas["DT_COMPTC"] = pd.to_datetime(cotas["DT_COMPTC"], errors="coerce")
        cotas["VL_QUOTA"] = pd.to_numeric(cotas["VL_QUOTA"], errors="coerce")
        cotas = cotas[
            (cotas["DT_COMPTC"] <= fim) & (cotas["VL_QUOTA"] > 0)
            & np.isfinite(cotas["VL_QUOTA"])
        ]
        yield cotas.sort_values("DT_COMPTC", ascending=False, kind="stable").drop_duplicates(
            ["CNPJ_FUNDO", "DT_COMPTC"]
        )


def carregar_janela_cotas(cnpjs, referencia, retornos, subclasses=None):
    """Retorna a cota-base e até N cotas seguintes por fundo."""
    pendentes = set(cnpjs)
    contagens = {}
    partes = []
    for mes in meses_de_cotas(pendentes, referencia, subclasses):
        for cnpj, cotas in mes.groupby("CNPJ_FUNDO", sort=False):
            faltam = retornos + 1 - contagens.get(cnpj, 0)
            parte = cotas.head(faltam)
            partes.append(parte)
            contagens[cnpj] = contagens.get(cnpj, 0) + len(parte)
            if len(parte) == faltam:
                pendentes.remove(cnpj)
        if not pendentes:
            break
    if not partes:
        return pd.DataFrame(columns=["CNPJ_FUNDO", "DT_COMPTC", "VL_QUOTA", "ID_SUBCLASSE"])
    return pd.concat(partes, ignore_index=True).sort_values(["CNPJ_FUNDO", "DT_COMPTC"])
