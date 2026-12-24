d <- read.csv("cueing_trials.csv")
d <- subset(d, rt > 200 & rt < 2000)
aggregate(rt ~ participant + validity + soa, d, mean)
