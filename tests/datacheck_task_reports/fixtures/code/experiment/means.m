T = readtable('data.csv');
T = T(T.rt > 200 & T.rt < 2000, :);
m = mean(T.rt);
boxplot(T.rt, T.condition)
