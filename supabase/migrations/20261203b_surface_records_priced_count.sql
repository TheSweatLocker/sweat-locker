-- 20261203b — surface_records.priced_count (B296)
--
-- WHY. `_pick_generic_sides` falls back to -110 whenever it cannot find a
-- real price, and `_aggregate` happily turned that assumption into a
-- published ROI. NCAAB sides shipped roi=+1.46 lifetime with 0 of 141
-- picks graded on a real price. A flat price has already inverted a record
-- in this repo twice: the same rows read +23.52% flat and -13.08% at
-- posted odds, and the 12-02 grading pass repeated it at a cost of 7.6 ROI
-- points.
--
-- WHAT CHANGED IN CODE. Units and ROI now count only picks graded on a
-- REAL price; wins, losses and hit rate still count every pick, because
-- they do not depend on a price. roi_pct and units_net come back NULL when
-- nothing in the window was priced, instead of a number built on -110.
--
-- This column publishes the denominator so the two can be told apart: a
-- surface reading 74-67 with priced_count 27 is saying its ROI rests on 27
-- bets, not 141. Every rate on this product is supposed to show its n.

ALTER TABLE public.surface_records
    ADD COLUMN IF NOT EXISTS priced_count integer;

COMMENT ON COLUMN public.surface_records.priced_count IS
    'B296: how many of picks_count were graded on a REAL stored price. '
    'units_net and roi_pct are computed over these only; wins/losses/'
    'hit_rate cover every pick. NULL roi_pct means nothing was priced.';
