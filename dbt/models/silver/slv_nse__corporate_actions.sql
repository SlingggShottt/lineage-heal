with

-- One version of each ex-date's file: the latest to arrive. NSE reorders the same records
-- between requests, so nothing here may depend on their order.
latest as (
    select * from {{ latest_version_rows(ref('brz_nse__corporate_actions'), 'nse', 'corporate_actions') }}
),

-- NSE can list one action twice with different date fields (Norben Tea's EGM on 23 December
-- 2024: once with a record date, once with book-closure dates). They are one action, so they
-- become one row carrying every date given; max() picks the non-null value of each.
merged as (
    select
        ex_date,
        symbol,
        series,
        subject,
        max(isin) as isin,
        max(company_name) as company_name,
        max(face_value_inr) as face_value_inr,
        max(record_date) as record_date,
        max(book_closure_start_date) as book_closure_start_date,
        max(book_closure_end_date) as book_closure_end_date,
        max(no_delivery_start_date) as no_delivery_start_date,
        max(no_delivery_end_date) as no_delivery_end_date,
        max(_file_version) as _file_version,
        max(_source_file) as _source_file,
    from latest
    group by ex_date, symbol, series, subject
),

-- The same wording is spelled many ways ("Rs 5", "Re. 5", "Rs5", "Per Sh"), sometimes with
-- stray double spaces. Matching uses a lower-cased, whitespace-collapsed copy.
collapsed as (
    select
        *,
        lower(regexp_replace(trim(subject), '\s+', ' ', 'g')) as _collapsed
    from merged
),

-- Rarer spellings put the amount elsewhere: "Rs - 26" and "Rs -10" (COLPAL, 22 May 2024),
-- "Rs Per 0.50 Share" (AGIIL, 19 March 2025) and "1 Rs Per Share" (PRIMESECU, 20 June 2024).
-- Each is rewritten as "rs <amount>", so the extractors below need only one form.
described as (
    select
        *,
        regexp_replace(
            regexp_replace(
                regexp_replace(_collapsed, '\b(r[se])\.? ?- ?(\d)', '\1 \2', 'g'),
                '\b(r[se])\.? per (\d+(?:\.\d+)?)', '\1 \2 per', 'g'
            ),
            '(\d+(?:\.\d+)?) (r[se])\b', '\2 \1', 'g'
        ) as _text
    from collapsed
),

-- Until July 2025 NSE also listed general meetings ("Annual General Meeting", "Extra-Ordinary
-- General Meeting" and other spellings), 843 of them from January 2024. A meeting with a dividend
-- is a dividend, so it is matched after the dividend rule. A consolidation ("from Re 1 per share
-- to Rs 10 per share") is a split in reverse, and the same face values describe it. NSE also
-- abbreviates "Distributn" and writes a rights ratio as "11: 50". A capital reduction, the
-- redemption of a government security, a scheme of arrangement (a bonus of preference shares)
-- and a rights issue of other securities ("Rights - 7 Ccps And 7 Warrants:40") are recognised
-- but carry no numbers this model reads (LH-143).
classified as (
    select
        *,
        case
            when _text like 'distribut%' then 'distribution'
            when _text like '%dividend%' and _text not like 'scheme of arrangement%' then 'dividend'
            when
                _text like 'face value split%'
                or _text like '%sub-division%'
                or _text like 'consolidation of%'
                then 'split'
            when regexp_matches(_text, '^bonus \d+:\d+$') then 'bonus'
            when regexp_matches(_text, '^rights \d+: ?\d+') then 'rights'
            when _text like 'buy back%' or _text like 'buyback%' then 'buyback'
            when _text like 'demerger%' then 'demerger'
            when _text like 'interest payment%' then 'interest'
            when _text like '%general meeting%' then 'meeting'
            when _text like 'capital reduction%' then 'capital_reduction'
            when _text like 'redemption%' then 'redemption'
            when _text like 'scheme of arrangement%' then 'arrangement'
            when _text like 'rights%' then 'rights_securities'
            else 'other'
        end as action_type
    from described
),

conformed as (
    select
        ex_date,
        symbol,
        series,
        isin,
        company_name,
        subject,
        action_type,
        case action_type
            -- One announcement can hold several payments (a regular and a special dividend): add them.
            when 'dividend' then list_sum(list_transform(
                regexp_extract_all(_text, '\br[se]\.?\s*(\d+(?:\.\d+)?)', 1),
                x -> try_cast(x as decimal(18, 4))
            ))
            -- A distribution states its total first and then the parts that make it up.
            when 'distribution' then try_cast(
                regexp_extract(_text, '\br[se]\.?\s*(\d+(?:\.\d+)?)', 1) as decimal(18, 4)
            )
        end as cash_amount_inr,
        case when action_type = 'split' then try_cast(
            regexp_extract(_text, 'from r[se]\.? ?(\d+(?:\.\d+)?)', 1) as decimal(18, 4)
        ) end as split_old_face_value_inr,
        case when action_type = 'split' then try_cast(
            regexp_extract(_text, 'to r[se]\.? ?(\d+(?:\.\d+)?)', 1) as decimal(18, 4)
        ) end as split_new_face_value_inr,
        case when action_type in ('bonus', 'rights') then try_cast(
            regexp_extract(_text, '^(?:bonus|rights) (\d+): ?\d+', 1) as bigint
        ) end as ratio_new,
        case when action_type in ('bonus', 'rights') then try_cast(
            regexp_extract(_text, '^(?:bonus|rights) \d+: ?(\d+)', 1) as bigint
        ) end as ratio_held,
        -- The currency is sometimes missing ("@ Premium 91"), so it is optional.
        case when action_type = 'rights' then try_cast(
            regexp_extract(_text, 'premium (?:r[se]\.? ?)?(\d+(?:\.\d+)?)', 1) as decimal(18, 4)
        ) end as rights_premium_inr,
        face_value_inr,
        record_date,
        book_closure_start_date,
        book_closure_end_date,
        no_delivery_start_date,
        no_delivery_end_date,
        _file_version,
        _source_file,
    from classified
)

select * from conformed
