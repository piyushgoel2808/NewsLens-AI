# Stage A.5: Headline Cleanliness & Editorial Preservation Audit

## Overview

- Source: `Newspaper demo/Pioneer English Delhi 10-11.pdf` (Pages 1, 6, 8)
- Total Evaluated Headings: 19
- Kickers Detected & Stripped: 5

## Before / After Comparison Table

| Page | Type | Raw Heading (Before) | Cleaned Headline (After) | Kicker Stripped? |
|---|---|---|---|---|
| Page 1 | `headline` | GREAT OFFERS! | GREAT OFFERS! | — Preserved |
| Page 1 | `headline` | Scan to Subscribe | Scan to Subscribe | — Preserved |
| Page 1 | `headline` | PAGE 5 NATION Gaurav Bhatia slams Kharge over | Gaurav Bhatia slams Kharge over | ✅ Stripped |
| Page 1 | `headline` | PAGE 8 GLOBAL Union Minister Rijiju attends Hajj Conference ... | Union Minister Rijiju attends Hajj Conference in Saudi | ✅ Stripped |
| Page 1 | `headline` | PAGE 10 TECHAIDE Cotton, cables and | Cotton, cables and | ✅ Stripped |
| Page 1 | `headline` | PAGE 11 LAW & JUSTICE Public servant in | Public servant in | ✅ Stripped |
| Page 1 | `headline` | SPORTS Atiqa Mir finishes sixth on FIA World | Atiqa Mir finishes sixth on FIA World | ✅ Stripped |
| Page 1 | `headline` | SC QUESTIONS DELHI, STATES OVER VEHICLE EMISSIONS | SC QUESTIONS DELHI, STATES OVER VEHICLE EMISSIONS | — Preserved |
| Page 1 | `headline` | PM MODI AND ZELENSKYY HOLD TALKS AMID CONFLICT | PM MODI AND ZELENSKYY HOLD TALKS AMID CONFLICT | — Preserved |
| Page 6 | `banner_headline` | How Iran sank Netanyahu and Trump | How Iran sank Netanyahu and Trump | — Preserved |
| Page 6 | `headline` | What We Offer Returns as | What We Offer Returns as | — Preserved |
| Page 6 | `headline` | — DR MANASA NAGABHUSHANAM, DAIV | — DR MANASA NAGABHUSHANAM, DAIV | — Preserved |
| Page 6 | `headline` | G DAVID MILTON | MARUTHANCODE, | G DAVID MILTON | MARUTHANCODE, | — Preserved |
| Page 6 | `headline` | M PRADYU | KANNUR | M PRADYU | KANNUR | — Preserved |
| Page 6 | `headline` | BHAGWAN THADANI |MUMBAI | BHAGWAN THADANI |MUMBAI | — Preserved |
| Page 8 | `headline` | NEW DELHI | TUESDAY | NOVEMBER 10, 2026 | NEW DELHI | TUESDAY | NOVEMBER 10, 2026 | — Preserved |
| Page 8 | `headline` | Union Minister Rijiju attends Hajj Conference in Saudi | Union Minister Rijiju attends Hajj Conference in Saudi | — Preserved |
| Page 8 | `headline` | COP31 MUST ACCELERATE CLIMATE SOLUTIONS, SAYS STIELL | COP31 MUST ACCELERATE CLIMATE SOLUTIONS, SAYS STIELL | — Preserved |
| Page 8 | `banner_headline` | Tens of thousands march in Amsterdam, pressing Dutch Govt on... | Tens of thousands march in Amsterdam, pressing Dutch Govt on... | — Preserved |

## Page 6 Editorial & Opinion Integrity Verification

Audited 6 opinion/editorial blocks on Page 6:

- **Original**: How Iran sank Netanyahu and Trump
  - **Cleaned**: How Iran sank Netanyahu and Trump
  - **Substance Retention**: 100.0% (6/6 words)

- **Original**: What We Offer Returns as
  - **Cleaned**: What We Offer Returns as
  - **Substance Retention**: 100.0% (5/5 words)

- **Original**: — DR MANASA NAGABHUSHANAM, DAIV
  - **Cleaned**: — DR MANASA NAGABHUSHANAM, DAIV
  - **Substance Retention**: 100.0% (5/5 words)

- **Original**: G DAVID MILTON | MARUTHANCODE,
  - **Cleaned**: G DAVID MILTON | MARUTHANCODE,
  - **Substance Retention**: 100.0% (5/5 words)

- **Original**: M PRADYU | KANNUR
  - **Cleaned**: M PRADYU | KANNUR
  - **Substance Retention**: 100.0% (4/4 words)

- **Original**: BHAGWAN THADANI |MUMBAI
  - **Cleaned**: BHAGWAN THADANI |MUMBAI
  - **Substance Retention**: 100.0% (3/3 words)

## Verification Conclusion

- **Kicker Stripping Precision**: Section, page, and topic prefixes (e.g. `PAGE 5 NATION`, `SPORTS`) are completely eradicated from the article title.
- **Editorial Substance Preservation**: Legitimate editorial titles and opinion phrasing on Page 6 retain 100% of their substantive wording without over-eager regex destruction.
