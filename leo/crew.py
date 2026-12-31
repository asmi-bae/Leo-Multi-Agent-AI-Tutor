"""
Leo's tutoring crew — orchestration engine.

This module wires together all four agents into a sequential CrewAI pipeline
and exposes a high-level `run_tutoring_session` function used by the UI.

Orchestration pattern: **Sequential with feedback loop**
  1. Coordinator → analyses topic, creates study plan
  2. Explainer  → teaches the topic
  3. Quiz Master → generates structured quiz
  4. (Human-in-the-loop: student answers the quiz)
  5. Evaluator  → grades answers, identifies weak areas
  6. If score < 60%: loop back to Explainer for re-teaching, then re-quiz

Memory is enabled at the Crew level so agents share context across tasks.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from crewai import Agent, Crew, Process, Task
from dotenv import load_dotenv

from leo.agents import (
    create_coordinator,
    create_evaluator,
    create_explainer,
    create_quiz_master,
)
from leo.schemas import EvaluationOutput, QuizOutput, QuizQuestion, TopicEvaluation
from leo.tasks import (
    create_coordination_task,
    create_evaluation_task,
    create_explanation_task,
    create_quiz_task,
    create_reteach_task,
)

load_dotenv()

# ── Configuration ────────────────────────────────────────────────────────────
DEFAULT_MODEL = os.getenv("OPENAI_MODEL_NAME", "gpt-4o-mini")
MAX_RETEACH_ROUNDS = 2  # Prevent infinite feedback loops


@dataclass
class SessionState:
    """Tracks the state of a single tutoring session."""

    topic: str = ""
    student_name: str = "Student"
    user_role: str = "Student"
    difficulty: str = "Intermediate"
    detail_level: str = "Balanced"
    demo_mode: bool = False
    study_plan: str = ""
    lesson: str = ""
    quiz: QuizOutput | None = None
    quiz_raw: str = ""
    evaluation: EvaluationOutput | None = None
    reteach_count: int = 0
    agent_logs: list[dict] = field(default_factory=list)

    def log(self, agent: str, action: str, content: str) -> None:
        """Record an agent action for the UI activity feed."""
        self.agent_logs.append(
            {"agent": agent, "action": action, "content": content}
        )


class LeoTutor:
    """
    High-level orchestrator that runs CrewAI crews step-by-step,
    pausing between quiz generation and evaluation so the student
    can answer questions (human-in-the-loop).
    """

    def __init__(self, model: str | None = None, api_key: str | None = None):
        self.model = model or DEFAULT_MODEL
        resolved_key = (api_key or os.getenv("OPENAI_API_KEY", "")).strip()
        if resolved_key and not resolved_key.startswith("sk-your-"):
            os.environ["OPENAI_API_KEY"] = resolved_key
            self.demo_mode = False
        else:
            self.demo_mode = True

        self.state = SessionState(demo_mode=self.demo_mode)

        # Create agent instances (reused across crews when live API key is available)
        if not self.demo_mode:
            self._coordinator = create_coordinator(llm=self.model)
            self._explainer = create_explainer(llm=self.model)
            self._quiz_master = create_quiz_master(llm=self.model)
            self._evaluator = create_evaluator(llm=self.model)
        else:
            self._coordinator = None
            self._explainer = None
            self._quiz_master = None
            self._evaluator = None

    def _run_crew(self, agents: list[Agent], tasks: list[Task]) -> str:
        """Run a mini-crew and return the final raw output."""
        crew = Crew(
            agents=agents,
            tasks=tasks,
            process=Process.sequential,
            verbose=True,
            memory=True,
        )
        result = crew.kickoff()
        return result

    # ── Phase 1: Plan + Teach ────────────────────────────────────────────

    def plan_and_teach(
        self,
        topic: str,
        student_name: str = "Student",
        user_role: str = "Student",
        difficulty: str = "Intermediate",
        detail_level: str = "Balanced",
    ) -> str:
        """
        Run the Coordinator and Explainer agents.
        Returns the lesson content as a string.
        """
        self.state = SessionState(
            topic=topic,
            student_name=student_name,
            user_role=user_role,
            difficulty=difficulty,
            detail_level=detail_level,
            demo_mode=self.demo_mode,
        )

        # Coordinator creates study plan
        self.state.log(
            "🎯 Coordinator",
            "Planning",
            f"Creating {difficulty} ({detail_level}) study plan for {user_role} '{student_name}': {topic}",
        )

        if self.demo_mode:
            self.state.log("📚 Explainer", "Teaching", f"Preparing {detail_level.lower()} lesson on: {topic}")
            if detail_level == "Concise":
                lesson = (
                    f"### {topic} — Quick Summary ({difficulty} | For {user_role}: {student_name})\n\n"
                    f"- **Core Idea:** **{topic}** is best mastered by breaking it into fundamentals, real-world patterns, and active practice.\n"
                    f"- **Analogy:** Think of learning **{topic}** like building with LEGO blocks—start with base bricks before assembling complex structures.\n"
                    f"- **Key Takeaway:** Focus on core rules first, then test yourself immediately."
                )
            elif detail_level == "Detailed":
                lesson = (
                    f"## {topic} — Deep-Dive Lesson ({difficulty} | For {user_role}: {student_name})\n\n"
                    f"### 1. Core Foundations\n"
                    f"**{topic}** establishes the building blocks needed for fluency and problem-solving. "
                    f"At the **{difficulty}** level, pay close attention to structure, context, and common pitfalls.\n\n"
                    f"### 2. Real-World Analogy\n"
                    f"Imagine **{topic}** as a city transit map: individual rules are stations, and real-world usage is how routes connect them efficiently.\n\n"
                    f"### 3. Practical Application & Edge Cases\n"
                    f"- Start with clear, simple examples before combining multiple concepts.\n"
                    f"- Watch out for common mistakes when switching between formal and everyday contexts.\n"
                    f"- Practice active recall by explaining each rule in your own words.\n\n"
                    f"> **Key Takeaway:** Mastering **{topic}** combines clear mental models with consistent self-testing."
                )
            else:
                lesson = (
                    f"## {topic} — Lesson ({difficulty} | For {user_role}: {student_name})\n\n"
                    f"**1. One-Line Summary:** **{topic}** is a structured skill built on clear rules, patterns, and real-world application.\n\n"
                    f"**2. Real-World Analogy:** Just like learning to drive, you learn the controls first, then practice in real traffic.\n\n"
                    f"**3. Core Breakdown:**\n"
                    f"- **Foundation:** Understand the core terminology and structure of {topic}.\n"
                    f"- **Application:** Apply {topic} in realistic {difficulty.lower()}-level scenarios.\n"
                    f"- **Verification:** Use quick checks to catch weak spots early.\n\n"
                    f"> **Key Takeaway:** Combine clear examples with active quizzing to lock in **{topic}**."
                )
            self.state.lesson = lesson
            self.state.log("📚 Explainer", "Completed", "Lesson delivered (Demo Mode)")
            return self.state.lesson

        coord_task = create_coordination_task(
            self._coordinator, topic, student_name, user_role, difficulty, detail_level
        )

        # Explainer teaches
        self.state.log("📚 Explainer", "Teaching", f"Preparing lesson on: {topic}")
        explain_task = create_explanation_task(
            self._explainer, topic, difficulty, detail_level, user_role
        )

        result = self._run_crew(
            agents=[self._coordinator, self._explainer],
            tasks=[coord_task, explain_task],
        )

        self.state.lesson = str(result)
        self.state.log("📚 Explainer", "Completed", "Lesson delivered successfully")
        return self.state.lesson

    # ── Phase 2: Generate Quiz ───────────────────────────────────────────

    def generate_quiz(self, focus_areas: list[str] | None = None) -> QuizOutput:
        """
        Run the Quiz Master to create structured questions.
        Returns a QuizOutput pydantic model.
        """
        self.state.log(
            "🧩 Quiz Master", "Generating",
            f"Creating quiz for: {self.state.topic}"
        )

        if self.demo_mode:
            t = self.state.topic
            focus_note = f" (Focus: {', '.join(focus_areas)})" if focus_areas else ""
            self.state.quiz = QuizOutput(
                topic=t,
                questions=[
                    QuizQuestion(
                        question_number=1,
                        question=f"What is the best first step when learning {t}{focus_note}?",
                        options=[
                            "A. Memorize random trivia without context",
                            "B. Master the core foundational rules and structure",
                            "C. Skip straight to edge cases without examples",
                            "D. Avoid practicing with real scenarios",
                        ],
                        correct_answer="B",
                        explanation="Building a strong foundation first makes advanced concepts easier to grasp.",
                    ),
                    QuizQuestion(
                        question_number=2,
                        question=f"Why does Leo use real-world analogies when teaching {t}?",
                        options=[
                            "A. To connect abstract concepts to familiar intuition",
                            "B. To make the lesson longer",
                            "C. To replace all technical terms permanently",
                            "D. To skip evaluation",
                        ],
                        correct_answer="A",
                        explanation="Analogies bridge unfamiliar ideas with things you already understand.",
                    ),
                    QuizQuestion(
                        question_number=3,
                        question=f"In a {self.state.difficulty}-level study plan for {t}, what happens if you score below 60%?",
                        options=[
                            "A. The session ends immediately",
                            "B. The quiz deletes your progress",
                            "C. The Evaluator routes weak areas back to the Explainer for re-teaching",
                            "D. Only the Coordinator restarts",
                        ],
                        correct_answer="C",
                        explanation="Leo's feedback loop automatically re-teaches weak areas when score < 60%.",
                    ),
                    QuizQuestion(
                        question_number=4,
                        question=f"Which practice habit reinforces {t} most effectively?",
                        options=[
                            "A. Passive reading only",
                            "B. Active recall and self-testing with feedback",
                            "C. Ignoring incorrect answers",
                            "D. Studying without a structured plan",
                        ],
                        correct_answer="B",
                        explanation="Active recall combined with targeted feedback maximizes retention.",
                    ),
                ],
            )
            self.state.quiz_raw = self.state.quiz.model_dump_json(indent=2)
            self.state.log("🧩 Quiz Master", "Completed", "Quiz generated (Demo Mode)")
            return self.state.quiz

        quiz_task = create_quiz_task(
            self._quiz_master, self.state.topic, focus_areas
        )

        result = self._run_crew(
            agents=[self._quiz_master],
            tasks=[quiz_task],
        )

        # Parse the pydantic output
        try:
            if hasattr(result, "pydantic") and result.pydantic:
                self.state.quiz = result.pydantic
            else:
                # Fallback: try parsing the raw string
                raw = str(result)
                self.state.quiz = QuizOutput.model_validate_json(raw)
        except Exception:
            # Last resort: try to extract JSON from the text
            raw = str(result)
            # Find JSON-like content
            start = raw.find("{")
            end = raw.rfind("}") + 1
            if start != -1 and end > start:
                json_str = raw[start:end]
                self.state.quiz = QuizOutput.model_validate_json(json_str)
            else:
                raise ValueError(f"Could not parse quiz output: {raw[:200]}")

        self.state.quiz_raw = self.state.quiz.model_dump_json(indent=2)
        self.state.log("🧩 Quiz Master", "Completed", "Quiz generated successfully")
        return self.state.quiz

    # ── Phase 3: Evaluate Answers ────────────────────────────────────────

    def evaluate_answers(self, student_answers: dict[int, str]) -> EvaluationOutput:
        """
        Run the Evaluator on the student's answers.
        Returns an EvaluationOutput pydantic model.

        student_answers: {question_number: "A"/"B"/"C"/"D"}
        """
        # Format answers for the evaluator
        answers_text = "\n".join(
            f"Question {qn}: {ans}" for qn, ans in sorted(student_answers.items())
        )

        self.state.log(
            "✅ Evaluator", "Grading",
            f"Evaluating {len(student_answers)} answers"
        )

        if self.demo_mode and self.state.quiz is not None:
            evals = []
            weak_areas = []
            score = 0
            for q in self.state.quiz.questions:
                ans = student_answers.get(q.question_number, "?")
                is_ok = ans == q.correct_answer
                if is_ok:
                    score += 1
                else:
                    weak_areas.append(f"Question {q.question_number} ({self.state.topic})")
                evals.append(
                    TopicEvaluation(
                        question_number=q.question_number,
                        student_answer=ans,
                        correct_answer=q.correct_answer,
                        is_correct=is_ok,
                        feedback=q.explanation if not is_ok else "Correct!",
                    )
                )
            total = len(self.state.quiz.questions)
            pct = (score / total * 100.0) if total else 0.0
            needs_rt = pct < 60.0
            self.state.evaluation = EvaluationOutput(
                topic=self.state.topic,
                score=score,
                total=total,
                percentage=pct,
                evaluations=evals,
                weak_areas=weak_areas,
                needs_reteaching=needs_rt,
                overall_feedback=(
                    f"Great job, {self.state.student_name}! You mastered {self.state.topic}."
                    if not needs_rt
                    else f"Good effort, {self.state.student_name}! Let's review the weak areas below."
                ),
            )
            self.state.log(
                "✅ Evaluator", "Completed",
                f"Score: {score}/{total} ({pct:.0f}%) [Demo Mode]"
            )
            return self.state.evaluation

        eval_task = create_evaluation_task(
            self._evaluator,
            self.state.topic,
            self.state.quiz_raw,
            answers_text,
        )

        result = self._run_crew(
            agents=[self._evaluator],
            tasks=[eval_task],
        )

        # Parse evaluation result
        try:
            if hasattr(result, "pydantic") and result.pydantic:
                self.state.evaluation = result.pydantic
            else:
                raw = str(result)
                self.state.evaluation = EvaluationOutput.model_validate_json(raw)
        except Exception:
            raw = str(result)
            start = raw.find("{")
            end = raw.rfind("}") + 1
            if start != -1 and end > start:
                json_str = raw[start:end]
                self.state.evaluation = EvaluationOutput.model_validate_json(json_str)
            else:
                raise ValueError(f"Could not parse evaluation output: {raw[:200]}")

        self.state.log(
            "✅ Evaluator", "Completed",
            f"Score: {self.state.evaluation.score}/{self.state.evaluation.total} "
            f"({self.state.evaluation.percentage:.0f}%)"
        )

        return self.state.evaluation

    # ── Phase 4: Feedback Loop (Re-teach) ────────────────────────────────

    def should_reteach(self) -> bool:
        """Check if the Evaluator flagged the student for re-teaching."""
        if self.state.evaluation is None:
            return False
        return (
            self.state.evaluation.needs_reteaching
            and self.state.reteach_count < MAX_RETEACH_ROUNDS
        )

    def reteach(self) -> str:
        """
        Re-teach the weak areas identified by the Evaluator.
        Returns the re-teaching lesson content.
        """
        if self.state.evaluation is None:
            raise ValueError("No evaluation to base re-teaching on")

        self.state.reteach_count += 1
        weak = self.state.evaluation.weak_areas

        self.state.log(
            "🔄 Coordinator", "Re-routing",
            f"Student needs re-teaching on: {', '.join(weak)}"
        )
        self.state.log(
            "📚 Explainer", "Re-teaching",
            f"Round {self.state.reteach_count}: Focusing on weak areas"
        )

        if self.demo_mode:
            weak_bullets = "\n".join(f"- **{w}:** Review the core rule and try another example." for w in weak)
            lesson = (
                f"### Focused Re-Teaching: {self.state.topic} (Round {self.state.reteach_count})\n\n"
                f"Let's simplify the areas you missed:\n\n{weak_bullets}\n\n"
                f"> **Tip:** Focus on *why* each answer works, then retake the updated quiz below."
            )
            self.state.lesson = lesson
            self.state.log("📚 Explainer", "Completed", "Re-teaching delivered (Demo Mode)")
            return lesson

        reteach_task = create_reteach_task(
            self._explainer, self.state.topic, weak
        )

        result = self._run_crew(
            agents=[self._explainer],
            tasks=[reteach_task],
        )

        lesson = str(result)
        self.state.lesson = lesson
        self.state.log("📚 Explainer", "Completed", "Re-teaching delivered")
        return lesson
