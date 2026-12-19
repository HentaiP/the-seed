# RFC: social_crafting_v1 conversion profile

- Status: Draft
- Author: @kttcat
- Date: 2026-12-15
- Scope: seed/profiles/

> Since Seed Nexus v2 the YAML follows the conversion-profile format (`nexus_profile: 1`, see
> `nexus/NEXUS_PROTOCOL.md`): the 0.85 ratio, the cap and "world-exclusive items stay" below are its
> `skills.default_ratio`, `skills.cap` and `transfer`; magic is suspended; the currency block is kept as information.

## 1. Motivation
Townplace (World-Pack #2) declares conversion_profile social_crafting_v1.
The profile needs an upstream definition so cross-world conversion has
shared input fields, numeric rules, and a compatibility policy.

## 2. Detailed Design
Schema: social_crafting_v1.yaml in this directory.
Inbound: identity and display name carry over; skill proficiency scales
by 0.85, capped at 1000; world-exclusive items are stripped; generic
materials convert at face value; combat stats map to reputation tiers.
Outbound: currency converts at the receiving world rate; unspent balance
stays in the origin world; crafted items carry provenance (maker,
city pack, licence).
Currency: currency_id settlement_tokens (snake_case), display_name
supports multiple locales.

## 3. Compatibility
Additive only. Unknown fields are ignored. Breaking changes ship as a
new profile version. Existing world packs keep working unchanged.

## 4. Alternatives & Risks
Folding into an existing profile was considered; social_crafting has no
combat or magic conversion, so a separate profile keeps rules explicit.
Numeric values are provisional and marked as such.

## 5. Acceptance Criteria
- [x] Schema file attached and YAML-validated
- [ ] Maintainer review of provisional values
