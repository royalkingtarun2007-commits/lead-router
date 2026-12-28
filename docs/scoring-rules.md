# Scoring rules (all values editable in config/scoring-config.json)

Points (total capped 0-100): company size (30/20/12/5, unknown 8) + corporate email 10 + valid phone 5 +
source (booking 15, form 8, email 5, webhook 5) + target industry 10 + intent keywords (capped at +30, negatives subtract) .
Spam terms apply -40 and the lead is rejected. Tiers: Enterprise 70+ (or VIP domain), Mid-Market 40-69, Nurture below 40.
The AI intent pass returns intent + confidence; confidence below 0.6 raises a human-review flag. Message text is redacted first.
