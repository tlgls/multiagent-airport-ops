# XYZ Airlines Conditions of Carriage: Refunds and travel credit (mock)

## XYZ-RF-1 | Refund when you choose not to travel
kind: entitlement
applies_when: cancelled | delay_min>=180
summary: Because your flight was cancelled or delayed 3 hours or more, you may cancel and get a refund of the unused part of your ticket instead of travelling.
If XYZ cancels your flight, or delays its departure by 3 hours (180 minutes) or more, you may choose not to travel and receive a refund of the unused portion of your ticket, including taxes and paid seat or bag fees. This applies to all fare types, including Basic fares.

## XYZ-RF-2 | Refund of the unused part after declining rebooking
kind: entitlement
applies_when: declined
summary: Since you declined the rebooking options, you can request a refund of the unused part of your trip.
If you decline all rebooking options offered after a disruption, you can request a refund of the flights you did not take. Declining rebooking does not cancel the flights you have already completed.

## XYZ-RF-3 | How and when refunds are paid
kind: info
applies_when: always
summary: Refunds go back to the original form of payment within 7 business days (credit card) or 20 days (other payment).
Approved refunds are returned to the original form of payment. Credit card refunds are processed within 7 business days; refunds for cash, check or other payment types within 20 calendar days. XYZ does not convert a refund into travel credit without your consent.

## XYZ-RF-4 | Travel credit instead of a refund
kind: info
applies_when: always
summary: You may choose an XYZ travel credit instead of a refund; it is valid for 12 months.
Instead of a refund you may accept an XYZ travel credit for the full value of the unused ticket. Travel credits are valid for 12 months from the date of issue and can be used by the named passenger only.

## XYZ-RF-5 | Delays shorter than 3 hours
kind: info
applies_when: always
summary: A delay under 3 hours on a flight that still operates does not by itself qualify for a refund.
If your flight operates with a departure delay of less than 3 hours, the ticket is not refundable on account of the delay alone. Free rebooking (XYZ-RB-1) still applies if the delay causes you to miss a connection.
