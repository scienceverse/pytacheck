# the time of key_resp_2 in seconds
d <- subset(d, key_resp_2.rt < 3)
d <- subset(d, rt < 1e4)
d <- d[d[["rt"]] > 180, ]
d <- subset(d, abs(scale(rt_2)) < 3.5)
plot(sort(participants$age), sd = 1.5)
