#!/bin/bash
# ============================================================
# QQBot Agent — Run Test Suite
# 运行全部单元测试，覆盖 Agent / 会话 / 记忆 / 任务封装 / 工具等
# ============================================================
set -e

GREEN='\033[0;32m'
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR/QQBot"

echo -e "${BLUE}=========================================${NC}"
echo -e "${BLUE}   QQBot Agent — 运行测试套件${NC}"
echo -e "${BLUE}=========================================${NC}"

# 激活虚拟环境
if [ -f "$HOME/.virtualenvs/QQBotAgent/bin/activate" ]; then
    source "$HOME/.virtualenvs/QQBotAgent/bin/activate"
elif [ -f "../.venv/bin/activate" ]; then
    source "../.venv/bin/activate"
fi

echo -e "${GREEN}[INFO]${NC} 运行所有测试..."
echo ""

python -m pytest -q test_group_notices.py test_mcp_contract.py test_mcp_info.py test_skill_card_awaken.py test_character_effects.py
python -m unittest test_context_memory_phase1 test_reliability_p1 test_cognition_p23 test_experience_p4 test_legacy_migration test_mail_buttons test_group_behavior test_reverse_source test_x_web_fetch test_group_admin test_group_resources test_media_runtime -v
python -m unittest test_gacha_official -v
COGNITION_EXIT=$?

python test_agent.py
AGENT_EXIT=$?

python test_workspace.py
WS_EXIT=$?

# 剧情知识库（合成语料 + 人格白名单；无网络依赖，生产库缺失时自动 skip）
python test_story_kb.py
STORYKB_EXIT=$?

# L1 记忆引擎 benchmark（零依赖、确定性场景流；canary 失败如实记录但不算回归）
python benchmarks/memory/bench_engine.py
MEMBENCH_EXIT=$?

# 离线测速管线测试（从仓库根目录运行）
cd "$SCRIPT_DIR"
python -m unittest discover -s test -p test_resource_admin.py -v
python -m unittest discover -s test -p test_group_webui.py -v
python test/test_ag_skill_index.py
L1_EXIT=$?
python test/test_ag_trigger_engine.py
ENGINE_EXIT=$?
python test/test_path_resolve.py
PATH_EXIT=$?
python test/test_acting_value.py
ACTING_EXIT=$?
python test/test_aliases.py
ALIAS_EXIT=$?
python test/test_card_renderer_images.py
CARDIMG_EXIT=$?
python test/test_task_record.py
TASKREC_EXIT=$?
python test/test_character_lookup_and_heal.py
CHARHEAL_EXIT=$?
python test/test_redeem_code.py
REDEEM_EXIT=$?
python test/test_redeem_panel.py
REDEEMPANEL_EXIT=$?
python test/test_redeem_x_source.py
REDEEMX_EXIT=$?
python test/test_webui_wiki_gamedata.py
WIKIGD_EXIT=$?
python test/test_webui_model_plaza.py
PLAZA_EXIT=$?
python test/test_web_fetch.py
WEBFETCH_EXIT=$?
python test/test_survey_model.py
SURVEY_MODEL_EXIT=$?
python test/test_survey_draft.py
SURVEY_DRAFT_EXIT=$?
python test/test_survey_flow.py
SURVEY_FLOW_EXIT=$?
python test/test_browser_action.py
SURVEY_BROWSER_EXIT=$?
python test/test_find_source.py
FINDSRC_EXIT=$?
python test/test_lens.py
LENS_EXIT=$?
cd "$SCRIPT_DIR/QQBot"

EXIT_CODE=0
if [ $AGENT_EXIT -ne 0 ]; then EXIT_CODE=$AGENT_EXIT; fi
if [ $WS_EXIT -ne 0 ]; then EXIT_CODE=$WS_EXIT; fi
if [ $STORYKB_EXIT -ne 0 ]; then EXIT_CODE=$STORYKB_EXIT; fi
if [ $COGNITION_EXIT -ne 0 ]; then EXIT_CODE=$COGNITION_EXIT; fi
if [ $MEMBENCH_EXIT -ne 0 ]; then EXIT_CODE=$MEMBENCH_EXIT; fi
if [ $L1_EXIT -ne 0 ]; then EXIT_CODE=$L1_EXIT; fi
if [ $ENGINE_EXIT -ne 0 ]; then EXIT_CODE=$ENGINE_EXIT; fi
if [ $PATH_EXIT -ne 0 ]; then EXIT_CODE=$PATH_EXIT; fi
if [ $ACTING_EXIT -ne 0 ]; then EXIT_CODE=$ACTING_EXIT; fi
if [ $ALIAS_EXIT -ne 0 ]; then EXIT_CODE=$ALIAS_EXIT; fi
if [ $CARDIMG_EXIT -ne 0 ]; then EXIT_CODE=$CARDIMG_EXIT; fi
if [ $TASKREC_EXIT -ne 0 ]; then EXIT_CODE=$TASKREC_EXIT; fi
if [ $CHARHEAL_EXIT -ne 0 ]; then EXIT_CODE=$CHARHEAL_EXIT; fi
if [ $REDEEM_EXIT -ne 0 ]; then EXIT_CODE=$REDEEM_EXIT; fi
if [ $REDEEMPANEL_EXIT -ne 0 ]; then EXIT_CODE=$REDEEMPANEL_EXIT; fi
if [ $REDEEMX_EXIT -ne 0 ]; then EXIT_CODE=$REDEEMX_EXIT; fi
if [ $WIKIGD_EXIT -ne 0 ]; then EXIT_CODE=$WIKIGD_EXIT; fi
if [ $PLAZA_EXIT -ne 0 ]; then EXIT_CODE=$PLAZA_EXIT; fi
if [ $WEBFETCH_EXIT -ne 0 ]; then EXIT_CODE=$WEBFETCH_EXIT; fi
if [ $SURVEY_MODEL_EXIT -ne 0 ]; then EXIT_CODE=$SURVEY_MODEL_EXIT; fi
if [ $SURVEY_DRAFT_EXIT -ne 0 ]; then EXIT_CODE=$SURVEY_DRAFT_EXIT; fi
if [ $SURVEY_FLOW_EXIT -ne 0 ]; then EXIT_CODE=$SURVEY_FLOW_EXIT; fi
if [ $SURVEY_BROWSER_EXIT -ne 0 ]; then EXIT_CODE=$SURVEY_BROWSER_EXIT; fi
if [ $FINDSRC_EXIT -ne 0 ]; then EXIT_CODE=$FINDSRC_EXIT; fi
if [ $LENS_EXIT -ne 0 ]; then EXIT_CODE=$LENS_EXIT; fi
echo ""
if [ $EXIT_CODE -eq 0 ]; then
    echo -e "${GREEN}=========================================${NC}"
    echo -e "${GREEN}   全部测试通过 ✓${NC}"
    echo -e "${GREEN}=========================================${NC}"
else
    echo -e "${RED}=========================================${NC}"
    echo -e "${RED}   测试失败 ✗ (退出码: $EXIT_CODE)${NC}"
    echo -e "${RED}=========================================${NC}"
fi

exit $EXIT_CODE
