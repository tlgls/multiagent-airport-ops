# XYZ Airlines Customer Commitment: Compensation (mock)

## XYZ-CMP-1 | Goodwill compensation for long controllable delays
kind: entitlement
applies_when: cause=controllable, delay_min>=180 | cause=controllable, cancelled
summary: You qualify for goodwill compensation of 7,500 XYZ miles or a $75 travel credit (your choice).
When a disruption within XYZ's control delays your departure by 3 hours or more, or cancels your flight, XYZ offers goodwill compensation of either 7,500 XYZ Rewards miles or a $75 travel credit per passenger. Claim it through customer relations within 60 days. This is in addition to any refund or meal voucher.

## XYZ-CMP-2 | No compensation for events outside XYZ's control
kind: entitlement
applies_when: cause=uncontrollable, disrupted
summary: Because the cause was outside XYZ's control (for example weather), no cash or miles compensation applies, but free rebooking does.
XYZ does not pay compensation for delays or cancellations caused by weather, air traffic control restrictions, security events, strikes outside XYZ, or other extraordinary circumstances. Rebooking and refund rights still apply.

## XYZ-CMP-3 | Delays under 3 hours
kind: info
applies_when: always
summary: Delays of less than 3 hours do not qualify for goodwill compensation.
Goodwill compensation requires a departure delay of at least 3 hours or a cancellation. Shorter delays are not compensated, even when they are within XYZ's control.
