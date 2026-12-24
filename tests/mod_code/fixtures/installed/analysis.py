import pandas as pd

# mean reaction time per condition
df = pd.read_csv("data.csv")
print(df.groupby("condition")["rt"].mean())
