# XYZ Airlines Customer Care Plan: Meals and hotels during delays (mock)

## XYZ-CARE-1 | Meal vouchers
kind: entitlement
applies_when: cause=controllable, delay_min>=180 | cause=controllable, cancelled
summary: You are entitled to a meal voucher worth $15 per passenger for every 4 hours of waiting.
When a delay or cancellation within XYZ's control means you wait 3 hours or more beyond your scheduled departure, XYZ provides a meal voucher of $15 per passenger for every 4 hours of waiting. Vouchers are issued at the gate or by the airport service desk and can be used at most airport restaurants.

## XYZ-CARE-2 | Hotel and transport for overnight waits within XYZ's control
kind: entitlement
applies_when: cause=controllable, overnight
summary: Because the overnight wait is within XYZ's control, XYZ pays for a hotel room and ground transport to and from the hotel.
If a disruption within XYZ's control means you must wait overnight for your rebooked flight, XYZ provides a hotel room at a partner hotel near the airport plus ground transportation between the airport and the hotel. Ask the airport service desk for the hotel voucher. Hotel suggestions shown by this assistant are not bookings.

## XYZ-CARE-3 | Overnight waits caused by weather or other uncontrollable events
kind: entitlement
applies_when: cause=uncontrollable, overnight
summary: The overnight wait is caused by an event outside XYZ's control, so the hotel is not paid by XYZ, but you can ask for discounted partner hotel rates.
When an overnight wait is caused by weather, air traffic control, security or other events outside XYZ's control, XYZ does not pay for a hotel. You can ask the airport service desk for XYZ's distressed-passenger rates at partner hotels.

## XYZ-CARE-4 | Reimbursement of reasonable expenses
kind: entitlement
applies_when: cause=controllable, delay_min>=180 | cause=controllable, overnight | cause=controllable, cancelled
summary: If no voucher was available, you can claim reasonable meal, hotel and transport costs with receipts within 30 days.
If XYZ could not issue a voucher you were entitled to, you can submit receipts for reasonable meal, hotel and local transport expenses within 30 days of travel through the XYZ customer relations form. Alcohol, minibar and upgrades are not reimbursed.

## XYZ-CARE-5 | Unknown cause of delay
kind: info
applies_when: cause=unknown, disrupted
summary: The cause of this delay is not yet recorded, so meal and hotel entitlements are decided by an airport agent.
When the delay cause has not yet been recorded by XYZ operations, meal and hotel entitlements cannot be confirmed automatically. An airport service desk agent decides based on the cause once it is known.
