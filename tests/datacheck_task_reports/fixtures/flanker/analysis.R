d <- d |> group_by(participant) |> filter(abs(scale(rt)) < 2.5)
