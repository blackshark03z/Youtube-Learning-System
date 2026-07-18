# CLI Guide

```text
python -m youtube_learning_system status
python -m youtube_learning_system import analytics --input SNAPSHOT --output NORMALIZED_IMPORT
python -m youtube_learning_system review create --identity HANDOFF --publishing-package PACKAGE --analytics SNAPSHOT --output-dir REVIEW
python -m youtube_learning_system review validate --review-dir REVIEW
python -m youtube_learning_system learning approve --review-dir REVIEW --learning-id ID --reason REASON
python -m youtube_learning_system learning reject --review-dir REVIEW --learning-id ID --reason REASON
python -m youtube_learning_system brief export --review-dir REVIEW
```

All commands support `--help`, UTF-8 files, relative artifact references, and nonzero error exits.
