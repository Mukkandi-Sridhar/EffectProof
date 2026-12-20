# GitHub repository settings

Apply these when the repository is created (Settings, or the "About" panel on the repo page).

**Name:** effectproof

**Description:**

Auto-generated write verifiers for LLM agents. Proves tool side effects really happened before an agent reports "done". Stops false success and duplicate writes. LangChain and MCP adapters.

**Topics:**

llm-agents, agentic-ai, ai-agents, agent-reliability, agent-evaluation, ai-safety, guardrails, llm-guardrails, tool-use, function-calling, verification, runtime-verification, postconditions, hallucination-detection, langchain, mcp, model-context-protocol, tau-bench, benchmark, python

**Paper title, if one is written:** EffectProof: Automatically Generated Post-Condition Verifiers Stop False Success in Tool-Using LLM Agents

Use the same title on arXiv, LinkedIn and the repo, so a search for any one leads to the others.

With the GitHub CLI, after the repo exists:

```bash
gh repo edit Mukkandi-Sridhar/effectproof \
  --description "Auto-generated write verifiers for LLM agents. Proves tool side effects really happened before an agent reports \"done\". Stops false success and duplicate writes. LangChain and MCP adapters." \
  --add-topic llm-agents,agentic-ai,ai-agents,agent-reliability,agent-evaluation,ai-safety,guardrails,llm-guardrails,tool-use,function-calling,verification,runtime-verification,postconditions,hallucination-detection,langchain,mcp,model-context-protocol,tau-bench,benchmark,python
```
