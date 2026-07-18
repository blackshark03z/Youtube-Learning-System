# AI Integration Policy

AI settings are read from `LEARNING_AI_PROVIDER`, `LEARNING_AI_MODEL`, `LEARNING_AI_REASONING`, and `LEARNING_AI_ENABLED`. No model name appears in business logic.

Providers return structured diagnosis and learning proposals validated against schema 1.0.0. AI cannot alter analytics, thresholds, channel status, production, or approved stores. Tests use a mock provider; AI is disabled by default and live invocation is optional.
