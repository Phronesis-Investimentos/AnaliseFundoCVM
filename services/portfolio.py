import pandas as pd
from services.volatilidade import calcular_volatilidade_periodo
from services.janelas_cotas import carregar_janela_cotas


RETORNOS_36_MESES = 756


def carregar_historico_36meses(
    fundos: pd.DataFrame,
    data_referencia: str | pd.Timestamp | None = None,
    subclasses: dict[str, str | None] | None = None,
) -> pd.DataFrame:
    return carregar_janela_cotas(
        fundos["CNPJ_FUNDO"].dropna().astype(str).str.strip(),
        data_referencia,
        RETORNOS_36_MESES,
        subclasses,
    )


def calcular_correlacao(base_cotas: pd.DataFrame) -> pd.DataFrame:
    if base_cotas.empty:
        return pd.DataFrame()

    df = base_cotas.copy()
    df["CNPJ_FUNDO"] = df["CNPJ_FUNDO"].astype(str).str.strip()
    df["DT_COMPTC"] = pd.to_datetime(df["DT_COMPTC"], errors="coerce")
    df["VL_QUOTA"] = pd.to_numeric(df["VL_QUOTA"], errors="coerce")
    df = df.dropna(subset=["CNPJ_FUNDO", "DT_COMPTC", "VL_QUOTA"])
    df = df[df["VL_QUOTA"] > 0]
    df = df.sort_values(["CNPJ_FUNDO", "DT_COMPTC"]).drop_duplicates(["CNPJ_FUNDO", "DT_COMPTC"])

    # O primeiro dia de cada fundo não tem retorno. Na correlação, o pandas
    # usa somente as datas em que os DOIS fundos possuem retorno.
    df["RETORNO_DIARIO"] = df.groupby("CNPJ_FUNDO")["VL_QUOTA"].pct_change()
    retornos = df.pivot(index="DT_COMPTC", columns="CNPJ_FUNDO", values="RETORNO_DIARIO")
    return retornos.corr(method="pearson", min_periods=2)


def calcular_covariancia(base_cotas: pd.DataFrame, volatilidades: dict[str, float], pesos: dict[str, float] | None = None) -> pd.DataFrame:
    correlacao = calcular_correlacao(base_cotas)
    if correlacao is None or correlacao.empty:
        return pd.DataFrame()

    cnpjs = list(correlacao.columns)
    if not pesos:
        peso = 1 / len(cnpjs) if cnpjs else 0
        pesos = {cnpj: peso for cnpj in cnpjs}

    covariancia = pd.DataFrame(index=cnpjs, columns=cnpjs, dtype=float)
    for i in cnpjs:
        vol_i = volatilidades.get(i)
        peso_i = pesos.get(i, 0.0)
        for j in cnpjs:
            vol_j = volatilidades.get(j)
            peso_j = pesos.get(j, 0.0)
            corr = correlacao.loc[i, j]
            if pd.isna(vol_i) or pd.isna(vol_j) or pd.isna(corr):
                covariancia.loc[i, j] = None
                continue
            covariancia.loc[i, j] = corr * (vol_i / 100) * (vol_j / 100) * peso_i * peso_j
    return covariancia


def calcular_risk_attribution(covariancia: pd.DataFrame) -> pd.Series:
    if covariancia is None or covariancia.empty:
        return pd.Series(dtype=float)
    soma_colunas = covariancia.sum(axis=0, skipna=True)
    soma_total = covariancia.to_numpy(dtype=float).sum()
    if soma_total == 0 or pd.isna(soma_total):
        return pd.Series(0.0, index=covariancia.columns)
    return (soma_colunas / soma_total) * 100


def calcular_attribution(resultado: pd.DataFrame, pesos: dict[str, float] | None = None) -> pd.Series:
    if resultado is None or resultado.empty:
        return pd.Series(dtype=float)
    cnpjs = resultado["CNPJ_FUNDO"].tolist()
    if not pesos:
        peso = 1 / len(cnpjs) if cnpjs else 0
        pesos = {cnpj: peso for cnpj in cnpjs}
    rentabilidades = resultado.set_index("CNPJ_FUNDO")["RENTABILIDADE"]
    pesos_series = pd.Series({cnpj: pesos.get(cnpj, 0.0) for cnpj in cnpjs})
    return rentabilidades * pesos_series


def calcular_indice_attribution_risco(attribution: pd.Series, risco_atribuido: pd.Series) -> pd.Series:
    if attribution is None or attribution.empty or risco_atribuido is None or risco_atribuido.empty:
        return pd.Series(dtype=float)
    indice = pd.Series(index=attribution.index, dtype=float)
    for cnpj in attribution.index:
        risco = risco_atribuido.get(cnpj)
        if risco is None or pd.isna(risco) or risco == 0:
            indice.loc[cnpj] = None
        else:
            indice.loc[cnpj] = attribution.loc[cnpj] / abs(risco)
    return indice


def portfolio(
    fundos: pd.DataFrame,
    pesos: dict[str, float] | None = None,
    data_referencia: str | pd.Timestamp | None = None,
    subclasses: dict[str, str | None] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    fundos = fundos.copy()
    fundos["CNPJ_FUNDO"] = fundos["CNPJ_FUNDO"].astype(str).str.strip()

    base_cotas = carregar_historico_36meses(
        fundos,
        data_referencia=data_referencia,
        subclasses=subclasses,
    )
    correlacao = calcular_correlacao(base_cotas)

    print("\n=== MATRIZ DE CORRELAÇÃO ===")
    print(correlacao)

    if base_cotas.empty:
        return (pd.DataFrame(columns=["CNPJ_FUNDO", "RENTABILIDADE", "VOLATILIDADE"]), correlacao, pd.DataFrame())

    resultados = []
    for cnpj in fundos["CNPJ_FUNDO"].dropna().unique():
        df_fundo = base_cotas[base_cotas["CNPJ_FUNDO"] == cnpj]

        if len(df_fundo) < 2:
            continue

        cota_inicial = df_fundo.iloc[0]["VL_QUOTA"]
        cota_final = df_fundo.iloc[-1]["VL_QUOTA"]
        rentabilidade = ((cota_final / cota_inicial) - 1) * 100

        # A volatilidade usa exatamente o histórico disponível deste fundo.
        volatilidade = calcular_volatilidade_periodo(df_fundo) if len(df_fundo) >= 3 else None

        qtd = len(df_fundo)
        resultados.append({
            "CNPJ_FUNDO": cnpj,
            "RENTABILIDADE": rentabilidade,
            "VOLATILIDADE": volatilidade,
            "QTD_DIAS": qtd,
            "DATA_INICIAL": df_fundo["DT_COMPTC"].iloc[0],
            "DATA_FINAL": df_fundo["DT_COMPTC"].iloc[-1],
            "COTA_INICIAL": cota_inicial,
            "COTA_FINAL": cota_final,
        })

        if qtd <= RETORNOS_36_MESES:
            print(f"\n=== FUNDO COM MENOS DE {RETORNOS_36_MESES} RETORNOS ===")
            print(f"CNPJ: {cnpj}")
            print(f"Quantidade: {qtd}")
            print(f"Data inicial: {df_fundo['DT_COMPTC'].iloc[0]:%d/%m/%Y}")
            print(f"Data final: {df_fundo['DT_COMPTC'].iloc[-1]:%d/%m/%Y}")
            print(f"Cota inicial: {cota_inicial:.8f}")
            print(f"Cota final: {cota_final:.8f}")
            print(f"Rentabilidade: {rentabilidade:.2f}%")
            if volatilidade is not None:
                print(f"Volatilidade: {volatilidade:.2f}%")

    resultado = pd.DataFrame(resultados)

    volatilidades = resultado.set_index("CNPJ_FUNDO")["VOLATILIDADE"].to_dict() if not resultado.empty else {}
    covariancia = calcular_covariancia(base_cotas, volatilidades, pesos)

    risco_atribuido = calcular_risk_attribution(covariancia)
    resultado["RISCO_ATRIBUIDO"] = resultado["CNPJ_FUNDO"].map(risco_atribuido) if not resultado.empty else None

    attribution = calcular_attribution(resultado, pesos)
    resultado["ATTRIBUTION"] = resultado["CNPJ_FUNDO"].map(attribution) if not resultado.empty else None

    indice = calcular_indice_attribution_risco(attribution, risco_atribuido)
    resultado["ATTRIBUTION_POR_RISCO"] = resultado["CNPJ_FUNDO"].map(indice) if not resultado.empty else None

    return resultado, correlacao, covariancia
