# Policy retrieval evaluation

30 passenger-phrased questions over 22 policy clauses.

| Retriever | hit@1 | hit@3 | hit@5 | recall@3 | recall@5 | MRR |
|---|---|---|---|---|---|---|
| bm25 | 77% | 93% | 93% | 97% | 97% | 0.911 |

## bm25: per question

| | Question | Expected | Top 3 retrieved | Rank of best |
|---|---|---|---|---|
| ok | Will you pay for my hotel tonight? | XYZ-CARE-2 | XYZ-CARE-2, XYZ-CARE-3, XYZ-CARE-5 | 1 |
| top3 | Do I get a hotel if the overnight delay is because of a snowstorm? | XYZ-CARE-3 | XYZ-CARE-2, XYZ-CARE-3, XYZ-CARE-5 | 2 |
| ok | Can I get my money back if my flight is cancelled? | XYZ-RF-1 | XYZ-RF-1, XYZ-RF-3, XYZ-RF-2 | 1 |
| top3 | I don't want any of these flights, can I get a refund for the rest of my trip? | XYZ-RF-2 | XYZ-RB-3, XYZ-RF-1, XYZ-RF-2 | 3 |
| ok | How long does it take to get my refund on my credit card? | XYZ-RF-3 | XYZ-RF-3, XYZ-CMP-1, XYZ-RF-4 | 1 |
| ok | Can I take a travel credit instead of a refund? | XYZ-RF-4 | XYZ-RF-4, XYZ-RF-1, XYZ-RF-3 | 1 |
| MISS | My flight is only 90 minutes late, can I cancel and get refunded? | XYZ-RF-5, XYZ-RF-1 | XYZ-RF-1, XYZ-RF-2, XYZ-DEF-2 | 10 |
| ok | Do I get food vouchers while I wait? | XYZ-CARE-1 | XYZ-CARE-1, XYZ-CARE-4, XYZ-CARE-2 | 1 |
| ok | Will you give me something to eat? I've been waiting 4 hours because of a mechanical problem | XYZ-CARE-1 | XYZ-CARE-1, XYZ-DEF-1, XYZ-CARE-5 | 1 |
| ok | I paid for dinner and a taxi myself, can I get reimbursed? | XYZ-CARE-4 | XYZ-CARE-4, XYZ-RF-1, XYZ-CARE-1 | 1 |
| MISS | Nobody knows why my flight is late, do I get a meal voucher? | XYZ-CARE-5, XYZ-CARE-1 | XYZ-CARE-1, XYZ-CARE-4, XYZ-CMP-1 | 7 |
| ok | Do I get any compensation or miles for this delay? | XYZ-CMP-1 | XYZ-CMP-1, XYZ-CMP-2, XYZ-RF-1 | 1 |
| top3 | Will I be compensated for a weather delay? | XYZ-CMP-2 | XYZ-CMP-3, XYZ-CMP-2, XYZ-CMP-1 | 2 |
| top3 | My flight is delayed 2 hours because of crew, is there compensation? | XYZ-CMP-3, XYZ-CMP-1 | XYZ-DEF-2, XYZ-CMP-3, XYZ-CMP-1 | 2 |
| ok | Is there a change fee to switch to another flight? | XYZ-RB-1 | XYZ-RB-1, XYZ-RB-2, XYZ-RB-3 | 1 |
| ok | Do I have to pay the fare difference for the new flight? | XYZ-RB-1 | XYZ-RB-1, XYZ-BAG-1, XYZ-RF-1 | 1 |
| top3 | Can you put me on another airline if it's faster? | XYZ-RB-2 | XYZ-RB-1, XYZ-RB-2, XYZ-BAG-1 | 2 |
| ok | I missed my connecting flight because the first one was late, what happens now? | XYZ-RB-3 | XYZ-RB-3, XYZ-RB-5, XYZ-DEF-1 | 1 |
| ok | Is the seat held for me while I decide? | XYZ-RB-4 | XYZ-RB-4, XYZ-RB-1, XYZ-RB-2 | 1 |
| ok | Can I fly standby on an earlier flight today? | XYZ-RB-5 | XYZ-RB-5, XYZ-RB-2, XYZ-RB-1 | 1 |
| ok | What happens to my checked luggage if I'm rebooked? | XYZ-BAG-1 | XYZ-BAG-1, XYZ-RF-3, XYZ-RF-1 | 1 |
| ok | Do I need to pick up my suitcase during the overnight connection? | XYZ-BAG-1 | XYZ-BAG-1, XYZ-CARE-2, XYZ-CARE-3 | 1 |
| ok | Is a mechanical problem the airline's fault? | XYZ-DEF-1 | XYZ-DEF-1, XYZ-RB-2, XYZ-BAG-1 | 1 |
| ok | Does air traffic control count as within the airline's control? | XYZ-DEF-1 | XYZ-DEF-1, XYZ-CMP-2, XYZ-CARE-3 | 1 |
| ok | What counts as a significant delay? | XYZ-DEF-2 | XYZ-DEF-2, XYZ-RB-4, XYZ-CMP-3 | 1 |
| ok | Why can't you book me on a connection with only 40 minutes? | XYZ-DEF-3 | XYZ-DEF-3, XYZ-RB-4, XYZ-DEF-2 | 1 |
| ok | Can I get a refund on a basic economy ticket if the flight is cancelled? | XYZ-RF-1 | XYZ-RF-1, XYZ-RF-2, XYZ-RF-5 | 1 |
| ok | Who pays for the hotel when the crew timed out? | XYZ-CARE-2 | XYZ-CARE-2, XYZ-CARE-3, XYZ-CARE-5 | 1 |
| ok | How long is a travel credit valid? | XYZ-RF-4 | XYZ-RF-4, XYZ-CMP-1, XYZ-RF-3 | 1 |
| ok | How do I claim my 7,500 miles? | XYZ-CMP-1 | XYZ-CMP-1, XYZ-RF-3, XYZ-CARE-4 | 1 |
