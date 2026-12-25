library(dplyr)
d <- read.csv("data.csv")
d <- d %>% filter(rt > 200, rt < 4000)   # too fast, too slow
d2 <- subset(d, RT_sec >= 0.05)
d <- d[abs(scale(d$rt)) < 2.5, ]
x <- between(d$latency, 150, 3000)
m <- mean(age > 18)
aggregate(rt ~ Cue.Type + `set size`, d, mean)
d$group == "young adults"
ggplot(d, aes(x = cond, y = rt, colour = block)) + facet_wrap(~ session)
ddply(d, .(subject, load), summarise, m = mean(rt))
