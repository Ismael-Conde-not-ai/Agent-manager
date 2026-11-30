import json

from api.api_client import geminiAI, is_transient_llm_error  #, geminiEmbed, ollamaAI, ollamaEmbed
from core.contracts import (
    ErrorCategory,
    ErrorInfo,
    EvaluationResult,
)
from core.exceptions import EvaluationError
from core.prompting import UNTRUSTED_DATA_RULE, untrusted


class EvaluatorAgent:
    """
    Evaluates the outcome of an agent workflow.
    """
    def __init__(self, name = "EvaluatorAgent"):
        self.name = name

    def evaluate(self, goal, research, plan, execution):
        """
        Evaluate the overall performance of the agents based on the provided goal, research, plan, and execution results.
        """
        prompt = f"""
        You are an objective evaluator agent.
        Evaluate whether the execution actually achieved the goal.

        {UNTRUSTED_DATA_RULE}

        Goal:
        {untrusted("goal", goal)}

        Research:
        {untrusted("research", research)}

        Plan:
        {untrusted("plan", plan)}

        Execution results:
        {untrusted("execution_results", execution)}

        Rules:
        - Check the execution results, not just the plan.
        - A successful tool call does not automatically mean the goal was achieved.
        - If the goal is only partially achieved, return success=false.
        - Do not claim energy efficiency unless energy measurements support it.
        - If the evidence is insufficient, return success=false.
        - Return ONLY valid JSON in this exact format:

        {{
            "success": true,
            "evaluation": "Explain the evidence for the decision"
        }}
        """
        try:
            try:
                result = geminiAI(prompt).strip()
            except Exception as error:
                raise EvaluationError(
                    "Evaluation model execution failed.",
                    code="evaluation_model_failed",
                    # A provider overload or timeout may pass on another try.
                    retryable=is_transient_llm_error(error),
                    cause=error,
                ) from error

            # Remove markdown code fences if the model adds them.
            if result.startswith("```"):
                result = result.split("\n",1)[1]
                result = result.rsplit("```",1)[0].strip()

            data = json.loads(result)

            if not isinstance(data, dict):
                raise ValueError("Evaluation result is not a JSON object")

            if not isinstance(data.get("success"), bool):
                raise ValueError("'success' must be a boolean")

            if not isinstance(data.get("evaluation"), str):
                raise ValueError("'evaluation' must be a string")

            evidence = data.get("evidence", [])
            if not isinstance(evidence, list) or not all(
                isinstance(item, str) for item in evidence
            ):
                raise ValueError("'evidence' must be a list of strings")

            return EvaluationResult(
                success=data["success"],
                evaluation=data["evaluation"],
                evidence=evidence,
            )
        except (json.JSONDecodeError, ValueError, IndexError) as error:
            # Only the format checks above have messages written for
            # readers; parser errors are replaced by a fixed message.
            if isinstance(error, (json.JSONDecodeError, IndexError)):
                reason = "the response was not valid JSON"
            else:
                reason = str(error)
            return EvaluationResult(
                success=False,
                evaluation=(
                    "Error could not be parsed reliably. "
                    f"Reason: {reason}"
                ),
                error=ErrorInfo(
                    code="invalid_evaluation",
                    message=reason,
                    category=ErrorCategory.EVALUATION,
                ),
            )