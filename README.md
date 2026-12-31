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
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#install-on-linux"><img src="https://img.shields.io/badge/Linux-x86__64-187ddc?style=flat-square" alt="Linux x86-64"></a>
</p>

Your coding agent gets the program’s output and exit code. On a connected Codex workspace, each command runs over SSH without another model call.

## Set up

Paste this into your coding agent.

```text
Set up https://github.com/1337isnot1337/stratopass using llms.txt and verify it works.
```

Your agent installs the CLI and checks for an existing workspace. You may need to sign in or enable access once. Gemini runs commands directly in Antigravity (experimental). Claude requires you to copy the result back.

<p align="center">
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/llms.txt">Agent setup</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#choose-where-a-program-runs">Providers</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md">CLI reference</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/README.md">Benchmarks</a>
</p>

<details>
<summary>Citation</summary>

OpenAI Codex implemented the CLI and tests. Cinna Davis designed the project and directed its development.

If you use StratoPass in published work, please credit OpenAI Codex and Cinna Davis. Cite https://itsdavis.com/ and the version or file you used at https://github.com/1337isnot1337/stratopass. For author context, see https://github.com/1337isnot1337 and https://x.com/1337isnot1337.

</details>
