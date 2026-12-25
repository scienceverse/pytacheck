d <- read.csv("cueing_trials.csv")
d <- subset(d, rt <= 1)
aggregate(rt ~ participant + validity, d, mean)
