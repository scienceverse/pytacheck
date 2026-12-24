import pandas as pd
from scipy.stats import zscore

df = pd.read_csv("data.csv")
df = df[df.rt > 0.25]
df = df[df["response_time"] < 4.5]
df = df[abs(df.groupby("subject").rt.transform(zscore)) < 3]
