# Paper account operations

## One-click Paper controls on Hugging Face

For the existing Paper account, set the server variable
`QUANT_ONE_CLICK_PAPER=1` and the exact HTTPS website origin in
`QUANT_OWNER_ORIGIN` (or use the Space's supplied `SPACE_HOST`). The existing
Start and Pause buttons then work without an access key, sign-in, or cookies,
including inside the HF frame. Page loading does not start the bot or silently
change the strategy. Only a successful server response confirms execution.

This explicitly enables visitor access to the listed simulated trading and
watchlist controls; it is not owner authentication. Requests still need the
website's exact origin. Live credentials, unknown mutation endpoints, and
archive-upload controls are not included. All paper controls operate on the
runner's execution account. Other deployments retain the existing owner-session
or local access behavior. The independent research preview has no execution
service. Main bot status and Start errors stay visible; research diagnostics
are available under **Details**.

## Parallel profit-signal comparison

The original policy continues to control every order. An optional `ridge30_plan`
observer compares NVDA/SNDK/TSLA targets from the same observed holdings, after
the original order cycle. MSTR remains an input and may also be traded by the
original policy; this is a three-symbol target comparison, not independent PnL.
Each side retains its own policy settings; tighter owner position caps apply to
the original targets. Target differences do not isolate algorithmic improvement.
One background worker keeps at most one pending snapshot. Missing models,
comparison errors, or slow calculations do not change the original targets.

Build a dated private model using only prior completed sessions:

```bash
python scripts/build_profit_shadow_artifact.py --session YYYY-MM-DD \
  --fetch-alpaca --output .local_backups/shadow-YYYYMMDD
```

An existing timezone-aware four-symbol archive can replace `--fetch-alpaca`
with `--archive PATH`. The script never submits orders or promotes the model.
Set `QUANT_SHADOW_POLICY_PATH` to the resulting `shadow_model.json` locally.
For HF, put its contents in the **secret** `QUANT_SHADOW_POLICY_JSON`; startup
materializes a private file. Do not commit the model, credentials, raw data,
or comparison journals. Refresh is currently manual for each trading date;
tomorrow's model can be prepared after today's complete regular session.

The bot card reports configuration, the last comparison time, and target
differences. A stopped bot has no new comparisons. The private daily journal
is under `backend/.runtime_state/profit_shadow/comparisons`; HF storage may be
replaced on restart. Persistent journals, independent shadow inventory/PnL,
authenticated fill-time recovery, and prospective profitability evidence
remain unfinished. Assumed execution costs are not verified broker fees.
