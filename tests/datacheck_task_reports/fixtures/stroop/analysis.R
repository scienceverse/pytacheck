trials <- read.csv("stroop_trials.csv")
# very slow responses
trials <- subset(trials, rt <= 3000)
aggregate(rt ~ participant + congruency, trials, mean)
