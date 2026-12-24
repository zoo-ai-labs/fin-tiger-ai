"""阶段1（11.5.1）：九问路由契约，不连接数据库、不调用真实模型。
阅读链路：routing fixture → Router.resolve → JevRouter.classify → structured_call
→ RecordingRouterModel.json → FakeRepository.snapshot → Scope。
重点：Scope 是服务端授权结果；Q5 必须绑定原批次、窗口和候选集合。
"""

import time
import logging
from types import SimpleNamespace
from uuid import UUID, uuid4
import pytest
from smart_money_agent.questions import q3, q4, q7, q9, legacy_steady as q6, LEGACY_RERANK as Q5
from smart_money_agent.errors import AgentError
from smart_money_agent.models import ChatRequest
from smart_money_agent.routing import Router
from smart_money_agent.llm.providers import MockModel

LATEST = str(UUID("11111111-1111-4111-8111-111111111111"))
SOURCE = str(UUID("22222222-2222-4222-8222-222222222222"))
logger = logging.getLogger(__name__)


class RecordingRouterModel(MockModel):
    """记录路由调用以供断言；继承 MockModel，不发送 HTTP 请求。"""

    def __init__(self):
        self.calls = []

    async def json(self, purpose, payload, deadline):
        assert purpose == "route"
        self.calls.append(payload)
        return await super().json(purpose, payload, deadline)


class FakeRepository:
    """仅返回内存快照编号；没有连接池，也不执行 SQL。"""

    def __init__(self):
        self.requested = []

    async def snapshot(self, batch=None):
        self.requested.append(batch)
        return {"batch_id": batch or LATEST}


class FakeSessions:
    def __init__(self, target, candidates):
        self.target, self.candidates = target, candidates
        self.scenario, self.window = "similar_steady", 180
        self.calls = []

    async def source(self, conn, principal, session_id, request_id):
        self.calls.append((principal, session_id, request_id))
        return ({"batch_id": SOURCE}, {"scenario": self.scenario, "window_days": self.window, "wallet_ref": self.target}, self.candidates)


@pytest.fixture
def routing(wallets):
    repo = FakeRepository()
    sessions = FakeSessions(wallets[0], tuple(wallets[1:4]))
    router = Router(SimpleNamespace(json_retries=2), RecordingRouterModel(), repo, sessions)
    return router, repo, sessions


class TestNineQuestionRouting:
    @pytest.mark.parametrize("message", ["天气怎么样？", "帮我写一首诗", "推荐一家餐厅"])
    async def test_unknown_intent_does_not_read_market_snapshot(self, routing, message):
        router, repository, sessions = routing
        request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=message)
        scope = await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert scope.intent == scope.scenario == "unknown" and scope.batch_id is None
        assert len(router.model.calls) == 1
        assert not repository.requested and not sessions.calls

    async def test_routing_logs_explain_scope_without_user_text(self, routing, caplog):
        """阅读日志能找到授权结果，同时不泄露用户原文。"""
        caplog.set_level(logging.INFO)
        router, _, _ = routing
        marker = "private-question-marker"
        request = ChatRequest(
            request_id=uuid4(),
            session_id=uuid4(),
            message="最近30天收益最好的5个交易高手是谁？ " + marker,
        )
        await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert "route_classified" in caplog.text and "route_scope_bound" in caplog.text
        assert str(request.request_id) in caplog.text and "window_days=30 limit=5" in caplog.text
        assert "network=false" in caplog.text and "sql_query_started" not in caplog.text
        assert marker not in caplog.text

    @pytest.mark.parametrize(
        "question,scenario,intent,window,limit,wallet_required",
        [
            ("Q1", "top_wallets", "rank_query", 30, 5, False),
            ("Q2", "top_wallets", "rank_query", 180, 5, False),
            ("Q3", "top_win_rate", "rank_query", 30, 5, False),
            ("Q4", "similar_short", "similar_wallet", 30, 5, True),
            ("Q5", "similar_rerank", "similar_wallet", 30, 3, False),
            ("Q6", "similar_steady", "similar_wallet", 180, 5, True),
            ("Q7", "metric_definitions", "metric_explain", None, 4, False),
            ("Q8", "wallet_profile", "wallet_evaluate", 30, 1, True),
            ("Q9", "filtered_watchlist", "rank_query", 30, 10, False),
        ],
        ids=lambda value: value if str(value).startswith("Q") else None,
    )
    async def test_each_question_binds_authorized_scope(
        self, routing, wallets, question, scenario, intent, window, limit, wallet_required
    ):
        logger.info("routing_case question=%s model_mode=mock database=memory", question)
        router, repository, sessions = routing
        target = wallets[0]
        messages = {
            "Q1": "最近30天，Solana上收益最好的5个交易高手是谁？",
            "Q2": "最近180天，Solana上收益最好的5个交易高手是谁？",
            "Q3": q3(),
            "Q4": q4(target),
            "Q6": q6(target),
            "Q5": Q5,
            "Q7": q7(),
            "Q8": f"{target}这个钱包有哪些值得关注的特点？请用3点概括它的收益表现、交易活跃度和需要注意的地方。",
            "Q9": q9(),
        }
        request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=messages[question])
        source_request = uuid4()
        # Q5独立准备Q4来源；不依赖先运行其他测试。
        if question == "Q5":
            sessions.scenario, sessions.window = "similar_short", 30
        recent = (
            [{"request_id": source_request, "context_summary": {"scenario": "similar_short", "window_days": 30}}]
            if question == "Q5"
            else []
        )
        # 只执行到 Scope：此处尚未进入 SingleAgent，更没有调用榜单 SQL。
        scope = await router.resolve(request, "alice", None, recent, time.monotonic() + 1)
        # 同时断言模型被调用、slots 被校验、用户与批次被绑定，不能仅检查 intent。
        assert len(router.model.calls) == 1 and router.model.calls[0]["question"] == request.message
        assert (scope.scenario, scope.intent, scope.window_days, scope.limit) == (
            scenario,
            intent,
            window,
            limit,
        )
        assert scope.principal_id == "alice" and scope.session_id == str(request.session_id)
        if wallet_required:
            assert scope.wallet_address == target
        if question == "Q5":
            assert scope.batch_id == SOURCE and repository.requested == [SOURCE]
            assert scope.candidate_ids == tuple(wallets[1:4]) and scope.target_wallet == target
            assert scope.candidate_set_ref == str(source_request)
            assert sessions.calls == [("alice", request.session_id, source_request)]
        elif question == "Q7":
            assert scope.batch_id is None and not repository.requested and not sessions.calls
        else:
            assert scope.batch_id == LATEST and not sessions.calls

    @pytest.mark.parametrize(
        "question,parameters",
        [
            ("最近30天收益最好的5个交易高手是谁？", {"window_days": 180}),
            ("最近30天收益最好的5个交易高手是谁？", {"limit": 10}),
            ("帮我挑10个近180天盈利的高手做成观察清单", {}),
            ("帮我挑10个近30天盈利的高手做成观察清单", {"min_win_rate": "0.9"}),
        ],
    )
    async def test_conflicting_user_parameters_require_clarification(self, routing, question, parameters):
        router, repository, _ = routing
        request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=question, parameters=parameters)
        with pytest.raises(AgentError) as exc:
            await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert exc.value.code == "NEEDS_CLARIFICATION" and not repository.requested

    async def test_user_reported_numbers_do_not_replace_wallet_identity(self, routing):
        router, repository, _ = routing
        request = ChatRequest(
            request_id=uuid4(),
            session_id=uuid4(),
            message="这个钱包最近赚了420 SOL，胜率58%，交易34种币，表现怎么样？",
        )
        with pytest.raises(AgentError) as exc:
            await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert exc.value.code == "NEEDS_CLARIFICATION" and not repository.requested

    async def test_context_reference_is_an_explicit_wallet_not_first_ranked_candidate(self, routing, wallets):
        router, _, _ = routing
        request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="这个钱包表现怎么样？")
        recent = [{"request_id": uuid4(), "context_summary": {"scenario": "top_wallets", "window_days": 30}}]
        with pytest.raises(AgentError) as exc:
            await router.resolve(request, "alice", None, recent, time.monotonic() + 1)
        assert exc.value.code == "NEEDS_CLARIFICATION"
        recent[0]["context_summary"]["wallet_ref"] = wallets[1]
        assert (
            await router.resolve(request, "alice", None, recent, time.monotonic() + 1)
        ).wallet_address == wallets[1]

    async def test_q5_needs_an_authorized_source(self, routing):
        router, repository, _ = routing
        request = ChatRequest(
            request_id=uuid4(),
            session_id=uuid4(),
            message="在刚才找到的这5个相似钱包里，哪些盈利更多？帮我排一下。",
        )
        with pytest.raises(AgentError) as exc:
            await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert exc.value.code == "NEEDS_CLARIFICATION" and not repository.requested

    @pytest.mark.parametrize(
        "scenario,intent",
        [
            ("top_wallets", "rank_query"),
            ("wallet_period_compare", "rank_query"),
            ("watchlist", "rank_query"),
            ("similar_short", "similar_wallet"),
            ("similar_steady", "similar_wallet"),
            ("similar_rerank", "similar_wallet"),
            ("performance", "wallet_evaluate"),
            ("wallet_profile", "wallet_evaluate"),
        ],
    )
    async def test_model_routes_non_regex_question_into_business_scope(
        self, routing, wallets, scenario, intent
    ):
        class JevDouble:
            async def json(self, purpose, payload, deadline):
                return {"intent": intent, "scenario": scenario}

        router, repository, _ = routing
        router.classifier.model = JevDouble()
        request = ChatRequest(
            request_id=uuid4(),
            session_id=uuid4(),
            message="请处理这一项请求",
            parameters={"wallet_address": wallets[0]},
        )
        recent = [{"request_id": uuid4(), "context_summary": {"scenario": "similar_steady"}}]
        scope = await router.resolve(request, "alice", None, recent, time.monotonic() + 1)
        assert scope.intent == intent and scope.scenario == scenario and repository.requested
        if scenario == "similar_rerank":
            assert scope.batch_id == SOURCE and scope.candidate_ids == tuple(wallets[1:4])

    @pytest.mark.parametrize(
        "decision",
        [
            {"intent": "rank_query", "scenario": "performance"},
            {"intent": "rank_query", "scenario": "execute_sql"},
            {"intent": "rank_query", "scenario": "top_wallets", "sql": "select 1"},
            {"intent": "rank_query", "scenario": "top_wallets", "window_days": True},
            {"intent": "rank_query", "scenario": "top_wallets", "window_days": 60},
            {"intent": "rank_query", "scenario": "top_wallets", "limit": 101},
        ],
    )
    async def test_bad_route_is_bounded_and_never_reads_database(self, routing, decision):
        calls = []

        class BadJev:
            async def json(self, purpose, payload, deadline):
                calls.append(payload)
                return decision

        router, repository, _ = routing
        router.classifier.model = BadJev()
        request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="请处理这一项请求")
        with pytest.raises(AgentError) as exc:
            await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert exc.value.code == "ROUTE_FAILED" and len(calls) == 3 and not repository.requested

    @pytest.mark.parametrize(
        "decision",
        [
            {"intent": "wallet_evaluate", "scenario": "performance"},
            {"intent": "rank_query", "scenario": "top_wallets", "window_days": 180},
            {"intent": "rank_query", "scenario": "top_wallets", "limit": 10},
        ],
    )
    async def test_model_cannot_override_explicit_question(self, routing, decision):
        class ConflictingJev:
            async def json(self, purpose, payload, deadline):
                return decision

        router, repository, _ = routing
        router.classifier.model = ConflictingJev()
        request = ChatRequest(
            request_id=uuid4(), session_id=uuid4(), message="最近30天收益最好的5个高手是谁？"
        )
        with pytest.raises(AgentError) as exc:
            await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert exc.value.code == "NEEDS_CLARIFICATION" and not repository.requested

    async def test_model_cannot_supply_missing_wallet(self, routing):
        class JevDouble:
            async def json(self, purpose, payload, deadline):
                return {"intent": "wallet_evaluate", "scenario": "performance"}

        router, repository, _ = routing
        router.classifier.model = JevDouble()
        request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="请处理这一项请求")
        with pytest.raises(AgentError) as exc:
            await router.resolve(request, "alice", None, [], time.monotonic() + 1)
        assert exc.value.code == "NEEDS_CLARIFICATION" and not repository.requested


async def test_numbered_q6_reference_selects_steady_source_after_renumbering(routing):
    router, _, sessions = routing
    short_id, steady_id = uuid4(), uuid4()
    request = ChatRequest(
        request_id=uuid4(), session_id=uuid4(),
        message="请对前面Q6返回的这些相似钱包按盈利排序",
    )
    recent = [
        {"request_id": short_id, "context_summary": {"scenario": "similar_short", "window_days": 30}},
        {"request_id": steady_id, "context_summary": {"scenario": "similar_steady", "window_days": 180}},
    ]
    scope = await router.resolve(request, "alice", None, recent, time.monotonic()+1)
    assert scope.candidate_set_ref == str(steady_id) and scope.window_days == 180
    assert sessions.calls == [("alice", request.session_id, steady_id)]
