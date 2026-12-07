# Business analysis

What the collected data says about Mobi's rebalancing problem, who acts on it,
and what the dashboard changes for them. The figures cover the last seven days
of live data, from 16:30 on 22 November to 16:30 on 29 November 2026
(Vancouver time). There were 1,020 snapshots of all 262 stations, one every
10 minutes.

## Summary

- **The problem is concentrated.** 154 of 262 stations were never empty. The
  20 stations that were empty most often account for 57 % of all empty time,
  and 10 stations account for 46 % of all full time.
- **Empty stations stay empty.** The median empty spell lasted 90 minutes, and
  87 % of empty time came from spells of two hours or more. A van sent within
  the hour removes most of that time.
- **Shortage outweighs surplus.** On average 209 station-hours per day had no
  bike to rent and 153 had no dock to return to. The network held about 1,960
  bikes for 4,949 docks (40 %).
- **The commute moves bikes in one direction.** On an average weekday morning,
  Downtown gains at least 38 bikes while the West End, East Van and
  Fairview & Mount Pleasant lose them. The evening reverses it.
- **Most of the value today comes from the rules, not the model.** The
  forecast is level with "no change" on live data so far. The action list
  works because empty and full spells are long and predictable.

## 1. Context and stakeholders

Mobi by Rogers runs Vancouver's public bike share. A station is useful only
when it has both a bike to rent and a free dock to return to. Riders move
bikes towards Downtown in the morning and back out in the evening, and Mobi's
vans move them back by hand. A van can visit only a few stations an hour, so
the question is which stations to visit, in what order and with how many
bikes.

| Stakeholder | Decision | Where the dashboard answers it |
|---|---|---|
| Dispatcher | Which stations to fix in the next hour, and which van loads come first | Bike inventory › Right now |
| Operations manager | Whether the data and the forecasts can be trusted today | Admin |
| Planner | Which stations need a routine move, more docks or fewer docks | Bike inventory › Plan ahead, One station |
| Rider | Whether it is safe to ride in the next hour, and what to watch out for | Riding safely |
| Data team | Whether the model beats "no change", and where | Admin, One station |

## 2. How the problem is measured

The feed does not report failed rentals or returns, and this project has no
trip or revenue data. The measure used here is therefore **unavailable time**:
how long a station had no bike (empty) or no free dock (full), counted in
10-minute snapshots and expressed as station-hours. Each empty station-hour is
an hour in which a rider at that station could not start a trip.

## 3. Findings

### 3.1 Size of the problem

| Measure | Empty (no bike) | Full (no dock) |
|---|---|---|
| Share of station time | 3.3 % | 2.4 % |
| Station-hours per day | 209 | 153 |
| Stations affected at least 10 % of the time | 25 | 24 |
| Stations affected at least 20 % of the time | 14 | n/a |

Stations were closed for renting in only 0.11 % of snapshots, so almost all
unavailable time comes from balance, not from outages.

### 3.2 A small set of stations causes most of it

| Station | Area | Time empty | Time full |
|---|---|---|---|
| Pharmaceutical Sciences | Kitsilano | 39 % | 0 % |
| Georgia & Homer | Downtown | 36 % | 0 % |
| Woodland & Graveley | East Van | 34 % | 0 % |
| Richards & Robson | Downtown | 32 % | 0 % |
| 4th & Commercial | East Van | 31 % | 0 % |
| Yaletown-Roundhouse Station | Downtown | 29 % | 28 % |
| Beatty & Nelson | Downtown | 0 % | 51 % |
| Point Grey & Bayswater | Kitsilano | 0 % | 36 % |
| Stanley Park - Second Beach South | West End | 0 % | 33 % |
| Columbia & 1st | Fairview & Mount Pleasant | 0 % | 29 % |

Most of these stations have only one problem: they run either empty or full.
Yaletown-Roundhouse is the exception, empty for 29 % of the week and full for
28 %, so it swings between the two extremes.

### 3.3 Spells are long

There were 409 empty spells in the week. Half lasted 90 minutes or more, a
quarter lasted 3.5 hours or more, and spells of two hours or longer make up
87 % of all empty time. A station that runs empty in the morning rush often
stays empty until a van arrives, so a next-hour plan is fast enough to remove
most of the lost time.

### 3.4 By area

| Area | Stations | Time empty | Time full |
|---|---|---|---|
| Downtown | 60 | 5.9 % | 4.3 % |
| Kitsilano | 60 | 3.2 % | 1.4 % |
| Fairview & Mount Pleasant | 67 | 2.8 % | 1.4 % |
| East Van | 44 | 2.3 % | 0.8 % |
| West End | 22 | 0.9 % | 5.0 % |
| Stanley Park & Coal Harbour | 9 | 0.3 % | 5.3 % |

Downtown has the most of both. The West End and Stanley Park run full far more
often than empty, which matches leisure riders who end their trips by the
water.

### 3.5 The commute sets the direction

Net bikes gained per weekday, from changes between snapshots. These are lower
bounds, because a pickup and a return in the same 10 minutes cancel out, and
changes of 8 bikes or more are treated as van moves and left out.

| Area | Morning, 7:00 to 10:00 | Evening, 16:00 to 19:00 |
|---|---|---|
| Downtown | +38 | -39 |
| West End | -30 | +13 |
| East Van | -18 | +13 |
| Fairview & Mount Pleasant | -16 | -3 |
| Kitsilano | -4 | +13 |
| Stanley Park & Coal Harbour | 0 | 0 |

Downtown fills in the morning and empties in the evening by about the same
amount. The pattern repeats every weekday, so these moves can be planned in
advance instead of being made only when a station has already failed.

### 3.6 Weather

In rainy hours, midday activity (11:00 to 14:00) was about 40 % lower than in
dry hours, while the morning commute held up or rose (8:00 to 10:00). The
week had few rainy hours, so this is a direction, not an estimate. In practice,
rain cuts leisure demand more than commuter demand.

## 4. What the dashboard changes

| Before | With the dashboard |
|---|---|
| Stations are found empty or full by riders, or on a van's round | "Right now" shows every empty and full station and lists the van loads for the stations forecast to run low or fill within the hour |
| The dispatcher chooses pickups and drop-offs from memory | Each station at risk has a suggested source or destination within 2 km, grouped into van loads of up to 20 bikes |
| No record of whether forecasts help | Every forecast is scored an hour later, and the dashboard falls back to "no change" wherever the model is not better |
| Routine moves rely on experience | "Plan ahead" shows the stations and hours where the same problem returns every weekday |
| Lost fares are invisible | Money lost is estimated per station and today, and "Plan ahead" ranks stations by it |
| Staffing ignores the weather | Tomorrow's plan applies the measured rain effect to the forecast: keep commute shifts, move a midday van to maintenance on wet days |
| Riders get no warning about the weather | "Riding safely" warns about rain, snow, ice, wind, fog and darkness in the next hour, area by area, with advice |

At 12:30 on 29 November the plan moved 133 bikes in 36 trips, and its 10 most
urgent trips moved 77 of them (58 %). Eight stations had no partner within
2 km and needed a van from farther away.

## 5. Recommendations

1. **Standing moves for chronic stations.** Pharmaceutical Sciences, Georgia &
   Homer, Richards & Robson and the other stations in 3.2 were unavailable for
   a quarter to a half of the week. A fixed morning and evening run to them
   would remove a large share of unavailable time without waiting for an
   alert.
2. **Use the next-hour list for everything else.** Long spells mean a one-hour
   plan is enough. The first 10 trips cover most of the bikes that need to
   move.
3. **Review dock counts where a station is always full.** Beatty & Nelson was
   full half the week. Extra docks, or a nearby overflow station, may cost
   less than repeated van visits. The same applies, in reverse, to stations
   that are always empty.
4. **Check Yaletown-Roundhouse more often.** It swings between empty and full,
   so it needs both deliveries and pickups, sometimes on the same day.
5. **Plan around Downtown's daily swing.** Bring bikes out of Downtown after
   the morning peak and back in after the evening peak, and treat rainy days
   as lighter at midday.

## 6. KPIs to track

| KPI | This week | Goal direction |
|---|---|---|
| Empty station-hours per day | 209 | down |
| Full station-hours per day | 153 | down |
| Share of empty time at the 20 worst stations | 57 % | down, as chronic stations get standing moves |
| Median length of an empty spell | 90 min | down, as vans arrive sooner |
| Corrected forecast error versus "no change" | level | below the baseline once a longer history is available |
| Data collected (share of expected snapshots) | 99 to 100 % per day | stay at or above 99 % |

The first four are computed from `station_status` alone, so they can be added
to the Admin tab without new data.

## 7. Cost

All parts run on free tiers: Neon Postgres, GitHub Actions, cron-job.org and
Render. The database held 94 MB on 29 November, against Neon's 1 GB free limit, and
old rows are deleted automatically. Of 1,009 pipeline runs up to 29 November,
999 succeeded.

## 8. Limits

- Seven days of late-November data. Summer demand, holidays and events are
  not in it.
- Unavailable time is a proxy. Without trip records, lost rentals and lost
  revenue cannot be counted.
- Flows from 10-minute snapshots understate real movement.
- The van capacity of 20 bikes and the 2 km search radius are assumptions to
  replace with Mobi's real fleet and service rules.
- The analysis predates the UBC area. Campus stations, such as Pharmaceutical
  Sciences, are counted under Kitsilano here; the dashboard now lists them
  under UBC.
