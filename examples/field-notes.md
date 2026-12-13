# Measuring a river

A field team can estimate the flow of a stream with a tape, a floating marker and a stopwatch. This example uses a **20 metre reach** and three timed runs to show how much a single observation can change the result.[^method]

## The measurements

| Run | Time (s) | Surface speed (m/s) |
| :- | -: | -: |
| 1 | 25 | 0.80 |
| 2 | 20 | 1.00 |
| 3 | 16 | 1.25 |

![The marker moves 20 metres downstream between two timing lines.](reach.svg "Figure 1. Start and stop the clock as the marker crosses each line.")

## From time to speed

For a fixed distance $d$, the speed is $v=d/t$. The median of the three speeds is **1.00 m/s**. The slowest run is 20% below that estimate, and the fastest is 25% above it.

> The marker follows one path on the surface. The water below it may travel at a different speed.

## Reproducing the result

The [measurements](#the-measurements) are small enough to check by hand. This Python example calculates the median directly.

~~~python
from statistics import median

def surface_speed(times, distance=20):
    speeds = [distance / t for t in times]
    return median(speeds)

print(surface_speed([25, 20, 16]))
~~~

For a longer series, the spread around the mean can be summarized by the sample standard deviation.

$$
s = \sqrt{\frac{1}{n-1}\sum_{i=1}^{n}(v_i-\bar{v})^2}
$$

The equipment budget leaves room for a second marker. Each costs $5, so a pair costs $10. Save the observation file in `$HOME/field-notes` and keep the raw times alongside the calculation.

[^method]: These are illustrative measurements. Estimating total discharge also requires the channel cross section and a representative velocity through it.
