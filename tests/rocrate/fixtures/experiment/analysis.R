d <- read.csv("data/flanker_raw.csv")
d <- subset(d, rt > 200 & rt < 1500 & correct == 1)
m <- tapply(d$rt, list(d$participant, d$congruency), mean)
write.csv(m, "results/participant means.csv")
