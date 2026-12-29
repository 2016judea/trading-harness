# Questions people bring, and the tool that answers each

Per `~/.claude/CLAUDE.md`, *Every question theme gets a tool* (2026-11-22). Counts are
PostHog `mcp_tool_call`, `site = trading-harness-mcp`, all time to 2026-11-22, test
traffic included (the live suite is part of it). Themes with no call yet are marked
**inferred**: they come from what an investor or trader asks a chatbot about a stock or
their own account, not from our logs.

## From the logs

| theme | user's words | calls | tool |
|---|---|---|---|
| a company's filings | "show me Apple's financials", "10 years of revenue" | 9 (7 input errors) | `as_reported_financials` |
| rebalance to targets | "what do I buy and sell to get to 60/40" | 9 (4 input errors) | `rebalance_order_list` |
| what I made | "what did I actually make, by stock" | 9 | `realized_pnl` |
| intrinsic value | "what's Coke worth", "reverse DCF" | 8 (4 input errors) | `owner_earnings_valuation` |
| stops on my positions | "is my stop actually resting" | 5 | `stop_coverage_check` |
| which is cheaper | "Coke or Pepsi" | 4 (2 input errors) | `compare_valuations` |

Every error on record is `input`: a ToolError from a bad or missing argument. Until
2026-11-22 the log didn't say which argument, so the 17 input errors can't be split
further. **Now logged:** `err_detail` (the schema miss, our words plus the argument
name, never a pasted value) and `attempted` (any tool name a caller reached for that
doesn't exist). Read both before the next pass.

### A watchlist in one call (logs, 2026-12-15 to 2026-12-29)

People walk a watchlist one ticker at a time, so each of these takes a list as well as
one ticker (`connector/batch.py`, shipped 2026-12-29).

| theme | user's words | calls in 14 days | tool and argument |
|---|---|---|---|
| filings for my list | "pull the financials for these 20" | 65, in runs of about 20, 25 and 13 | `as_reported_financials` `tickers` |
| is anything on my list cheap | "which of these are undervalued" | 26, ten or more in a row | `is_this_stock_undervalued` `companies` |
| cash flow across my list | "free cash flow for these" | runs of 3 to 5 | `free_cash_flow_history` `tickers` |
| what growth my list prices in | "what growth is each of these priced for" | runs of 3 to 5 | `growth_priced_into_stock` `companies` |

The words are inferred; the runs are measured. Call counts fall from here while work
rises, so read `items` (tickers in the call) and `not_done` on `mcp_tool_call`, not calls.
`err` now separates `no_annual_figures` (a new listing, or a company now
under a new SEC number: XOM and SYY on 2026-12-29) and
`no_company_facts` (SEC has no XBRL data, SPY for one) from `input`.

## Inferred themes, each with a door (shipped 2026-11-22)

| theme | user's words | tool | engine |
|---|---|---|---|
| over- or undervalued | "is MSFT overvalued", "intrinsic value of Deere" | `is_this_stock_undervalued` | owner_earnings_valuation |
| what the price expects | "what growth is priced into Nvidia" | `growth_priced_into_stock` | owner_earnings_valuation (reverse DCF first) |
| rank a few names | "which of my stocks is cheapest" | `which_stock_is_cheapest` | compare_valuations |
| free cash flow | "Apple's free cash flow", "10 years of FCF" | `free_cash_flow_history` | as_reported_financials, cfo - capex |
| dividends and buybacks | "can Verizon cover its dividend", "Apple buybacks" | `dividends_and_buybacks` | as_reported_financials |
| tax: short vs long term | "how much short-term gain did I have this year" | `short_vs_long_term_capital_gains` | realized_pnl lots, split at one year |
| tax: wash sales | "did I trigger a wash sale" | `wash_sale_check` | realized_pnl lots + buys within 30 days |
| tax: harvesting | "what can I tax-loss harvest" | `tax_loss_harvest_candidates` | positions export, totalGain < 0 |
| am I any good | "what's my win rate", "my worst trades" | `trading_win_rate` | realized_pnl |
| unprotected positions | "which stocks have no stop" | `positions_without_stop_loss` | stop_coverage_check |

## Gaps left, and why

| theme | user's words | why not yet |
|---|---|---|
| current price, charts | "what's AAPL trading at" | no price feed by design; the person or a cited quote supplies it |
| buy/sell call | "should I buy KO" | not advice; the valuation tools answer the question underneath |
| unrealized short vs long term | "which of my losses are long-term" | a positions export has no per-lot purchase date; needs a lot-level export |
| portfolio performance vs S&P | "did I beat the market" | needs a price history feed; same gap as the first row |
| options P&L | "what did I make on calls" | options rows are set aside (multipliers); needs a contract-aware matcher |

## The request board (2026-11-27)

| theme | user's words | tool | basis |
|---|---|---|---|
| can you add X | "can you add …", "I wish it did …", "does it support …" (when it does not) | `request_a_feature`; `list_feature_requests` and `upvote_feature_request` when it is already asked for | inferred (heistclips' board: requests arrive through the connector) |
| this is broken | "that's wrong", "the link doesn't work", "it errored" | `report_a_bug` | inferred |
| what else do you make | "do you have one for …", "what other connectors are there" | `other_brick_and_mortar_connectors` | inferred |

A `found: false` or out-of-coverage result names `request_a_feature` in its `next`.
