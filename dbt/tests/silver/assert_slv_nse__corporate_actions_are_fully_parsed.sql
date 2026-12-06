-- Every action of a recognised type must have the numbers that type needs. A gap means NSE
-- changed the wording of its descriptions, which is the kind of drift the parser should surface.
-- A dividend whose description holds no number at all ("Dividend - Rs  Per Sh/", SIYSIL on
-- 15 July 2024) is not new wording: NSE left the amount out, so there is nothing to parse.
-- A sub-division lowers the face value and a consolidation raises it (VERTOZ, Re 1 to Rs 10 on
-- 25 June 2025); a split the other way round was misread.
select
    ex_date,
    symbol,
    series,
    action_type,
    subject
from {{ ref('slv_nse__corporate_actions') }}
where
    (
        action_type in ('dividend', 'distribution')
        and (cash_amount_inr is null or cash_amount_inr <= 0)
        and regexp_matches(subject, '\d')
    )
    or (
        action_type = 'split'
        and (
            split_old_face_value_inr is null
            or split_new_face_value_inr is null
            or split_old_face_value_inr = split_new_face_value_inr
            or (subject ilike 'consolidation%')
            <> (split_new_face_value_inr > split_old_face_value_inr)
        )
    )
    or (
        action_type in ('bonus', 'rights')
        and (ratio_new is null or ratio_held is null or ratio_new <= 0 or ratio_held <= 0)
    )
