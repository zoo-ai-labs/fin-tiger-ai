# Migration validation

The original backend and the staged backend were tested against the same Python dependency environment, with each run explicitly importing its own source tree. All 944 selected test-case outcomes match exactly: 536 passed, 25 failed and 383 skipped; 11 live-model tests were deselected. The migration changes no backend Python or SQL business source (163 files compared). The failures are pre-existing contradictions in question numbering, result counts, routing and fallback wording; migration does not correct these business requirements.

Database integration tests were skipped because no test administrator DSN was configured. Live model tests were excluded. No ETL, snapshot publication, database migration or paid model call was performed. These checks do not establish database connectivity or live-provider availability.

The final-directory dependency, frontend and launcher checks are recorded below after execution. Backend tests remain visibly failing until the existing business-test discrepancies are resolved; they are not suppressed or relabelled as passing.

## Existing backend failures

- `tests.test_filtered_watchlist.test_current_q9_scope_is_independent_and_does_not_inherit_context[text0]`
- `tests.test_filtered_watchlist.test_current_q9_scope_is_independent_and_does_not_inherit_context[text1]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message2-parameters2]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message4-parameters4]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message5-parameters5]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message6-parameters6]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message7-parameters7]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message8-parameters8]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message9-parameters9]`
- `tests.test_filtered_watchlist.test_q9_conflicting_fixed_policy_is_rejected_before_query[message10-parameters10]`
- `tests.test_mock_http_api.TestMockHttpApi.test_unknown_and_prompt_injection`
- `tests.test_multi_round_evaluation.TestMultiRoundEvaluation.test_default_suite_is_exactly_nine_contextual_questions`
- `tests.test_question_routing.TestNineQuestionRouting.test_each_question_binds_authorized_scope[Q3-top_win_rate-rank_query-30-5-False]`
- `tests.test_question_routing.TestNineQuestionRouting.test_each_question_binds_authorized_scope[Q4-similar_short-similar_wallet-30-5-True]`
- `tests.test_question_routing.TestNineQuestionRouting.test_each_question_binds_authorized_scope[Q9-filtered_watchlist-rank_query-30-10-False]`
- `tests.test_rag_baseline.test_exact_user_questions_route_with_valid_addresses[\u5e2e\u6211\u627e\u6700\u591a2\u4e2a\u4e0e\u94b1\u5305 9rMH2XFbqzb7yPfhAUEU2zV7BEE7Hu44Xuw29DHvxTuZ \u6700\u8fd130\u5929\u4ea4\u6613\u8868\u73b0\u6700\u63a5\u8fd1\u7684\u94b1\u5305\uff0c\u5e76\u7528\u4e00\u53e5\u8bdd\u603b\u7ed3\u5b83\u4eec\u7684\u5171\u540c\u8868\u73b0\uff1b-similar_short-30]`
- `tests.test_rag_modes.test_real_repository_selects_distinct_templates_and_parameters[baseline]`
- `tests.test_unknown_fallback_demo.test_unknown_demo_uses_free_reply_without_changing_registered_navigation[unknown-True]`
- `tests.test_unknown_help.test_real_router_and_service_return_exact_guidance_without_market_reads[\u5929\u6c14\u600e\u4e48\u6837\uff1f]`
- `tests.test_unknown_help.test_real_router_and_service_return_exact_guidance_without_market_reads[\u5e2e\u6211\u5199\u4e00\u9996\u8bd7]`
- `tests.test_unknown_help.test_real_router_and_service_return_exact_guidance_without_market_reads[\u63a8\u8350\u4e00\u5bb6\u9910\u5385]`
- `tests.test_unknown_help.test_real_router_and_service_return_exact_guidance_without_market_reads[\u660e\u5929\u6709\u4ec0\u4e48\u7535\u5f71\u4e0a\u6620\uff1f]`
- `tests.test_unknown_help.test_mock_http_uses_the_same_exact_capability_guidance[\u5929\u6c14\u600e\u4e48\u6837\uff1f]`
- `tests.test_unknown_help.test_mock_http_uses_the_same_exact_capability_guidance[\u5e2e\u6211\u5199\u4e00\u9996\u8bd7]`
- `tests.test_win_rate_ranking.test_win_rate_route_binds_literal_count[\u6700\u8fd130\u5929Solana\u80dc\u7387TOP3\u7684\u94b1\u5305\u5730\u5740\uff1f-5]`

## Final-directory checks

- New virtual environment created in `backend-tiger-ai/.venv`; both editable Python package imports resolve to the new source directory. `pip check` passes.
- 63 installed Node package versions match the lockfile; dependencies are independent of the old frontend directory.
- Launcher tests: 7 passed. Root launcher/test Ruff checks pass.
- Production frontend build and frontend integration tests pass. Development, preview and production entrypoints were exercised against a local test backend, including authenticated request forwarding.
- Backend full non-live suite exactly matches the original baseline: 536 passed, 25 existing failures, 383 skipped, 11 deselected.
- Configuration/dependency checks pass; private configuration, dependencies and reports are excluded from the new root Git repository. No files have been committed and no remote has been configured.
- Detailed local reports: `backend-tiger-ai/reports/migration/` (excluded from Git).

No live API startup, chain synchronisation or database integration run was performed. Start PostgreSQL and both application services to perform the next manual end-to-end check.
