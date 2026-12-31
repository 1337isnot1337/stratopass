<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/1337isnot1337/stratopass/main/docs/assets/stratopass-dark.svg">
    <img src="https://raw.githubusercontent.com/1337isnot1337/stratopass/main/docs/assets/stratopass-light.svg" width="340" alt="StratoPass">
  </picture>
</p>

<p align="center"><strong>Run builds, tests and scripts on the cloud machines included in your AI subscriptions.</strong></p>

<p align="center">
  <a href="https://github.com/1337isnot1337/stratopass/releases/latest"><img src="https://img.shields.io/github/v/release/1337isnot1337/stratopass?style=flat-square&amp;color=187ddc" alt="Latest release"></a>
  <a href="https://github.com/1337isnot1337/stratopass/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/1337isnot1337/stratopass/ci.yml?branch=main&amp;style=flat-square&amp;label=tests" alt="Tests"></a>
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#install"><img src="https://img.shields.io/badge/Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-187ddc?style=flat-square" alt="Linux, macOS and Windows"></a>
</p>

<p align="center">
  <a href="https://itsdavis.com/stratopass/">
    <picture>
      <source media="(prefers-reduced-motion: reduce)" srcset="https://itsdavis.com/stratopass/poster.webp">
      <img src="https://itsdavis.com/stratopass/StratoPass.webp" width="900" alt="Watch StratoPass run 4,096 C++ checks in a Gemini workspace and return the result to the terminal.">
    </picture>
  </a><br>
  <a href="https://itsdavis.com/stratopass/">Watch with sound · 0:32</a>
</p>

Your coding agent gets stdout, stderr and the exit code. With SSH enabled on a Codex workspace, each command runs directly, with no extra model call.

## Set up

Paste this into your coding agent.

```text
Set up https://github.com/1337isnot1337/stratopass using llms.txt
```

Your agent installs the CLI and runs a small test when an authorized workspace is available. You may need to sign in or enable access once.

Gemini runs commands through Antigravity. Claude can return results automatically when session attachment is available. Both integrations are experimental.

<p align="center">
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/llms.txt">Agent setup</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#choose-where-a-program-runs">Providers</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md">CLI reference</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/README.md">Benchmarks</a>
</p>
