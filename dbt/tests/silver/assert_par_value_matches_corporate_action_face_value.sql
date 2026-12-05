-- The security master publishes par value in paise and corporate actions publish face value in
-- rupees. For an action on shares that does not change par value (a dividend, bonus, rights
-- issue or buy-back), the two feeds must agree once the master is converted to rupees. On real
-- data they matched for 1,812 of 1,816 such actions, and a master switched to rupees would
-- match none, so this catches a silent unit change that no single-feed check can see.
-- Splits are left out because par value moves, and distributions because their "face value"
-- is a unit issue price.
--
-- NSE states an action's face value as it is when the file is fetched, not on the ex-date,
-- while the master is a dated snapshot. A file fetched after a later split (as in a backfill)
-- therefore carries the post-split face value: TDPOWERSYS's dividend of 5 August 2026 says Re 1
-- after its split from Rs 2 on 24 August. Such an action is excused only when its face value is
-- exactly the new face value of a later split of the same symbol (LH-122).
select
    actions.ex_date,
    actions.symbol,
    actions.series,
    actions.action_type,
    actions.face_value_inr as corporate_action_face_value_inr,
    securities.par_value_inr as master_par_value_inr
from {{ ref('slv_nse__corporate_actions') }} as actions
inner join {{ ref('slv_nse__securities') }} as securities
    on securities.as_of_date = actions.ex_date
    and securities.symbol = actions.symbol
    and securities.series = actions.series
where
    actions.action_type in ('dividend', 'bonus', 'rights', 'buyback')
    and actions.face_value_inr is not null
    and securities.par_value_inr <> actions.face_value_inr
    and not exists (
        select 1
        from {{ ref('slv_nse__corporate_actions') }} as splits
        where splits.action_type = 'split'
            and splits.symbol = actions.symbol
            and splits.ex_date > actions.ex_date
            and splits.split_new_face_value_inr = actions.face_value_inr
    )
