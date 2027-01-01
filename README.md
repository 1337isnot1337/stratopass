<p align="center">
  <img src="https://raw.githubusercontent.com/1337isnot1337/stratopass/main/docs/assets/stratopass-wordmark.svg" width="364" alt="StratoPass">
</p>

<p align="center"><strong>Use the cloud compute in your ChatGPT plan for builds, tests and scripts.</strong></p>

<p align="center">
  <a href="https://github.com/1337isnot1337/stratopass/releases/latest"><img src="https://img.shields.io/github/v/release/1337isnot1337/stratopass?style=flat-square&amp;color=187ddc" alt="Latest release"></a>
  <a href="https://github.com/1337isnot1337/stratopass/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/1337isnot1337/stratopass/ci.yml?branch=main&amp;style=flat-square&amp;label=tests" alt="Tests"></a>
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#install"><img src="https://img.shields.io/badge/Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-187ddc?style=flat-square" alt="Linux, macOS and Windows"></a>
</p>

<p align="center">
  <a href="https://itsdavis.com/stratopass/">
    <picture>
      <source media="(prefers-reduced-motion: reduce)" srcset="https://itsdavis.com/stratopass/poster.webp?v=3">
      <img src="https://itsdavis.com/stratopass/StratoPass.webp?v=3" width="900" alt="StratoPass sends commands from your coding agent to Codex Cloud and returns the results to your laptop.">
    </picture>
  </a><br>
  <a href="https://itsdavis.com/stratopass/">Watch the 20-second demo</a>
</p>

StratoPass is a CLI that lets your coding agent run programs on a [Codex cloud machine](https://learn.chatgpt.com/docs/environments/cloud-environments#vm-specifications). Your agent gets the output and exit code back while your laptop stays free.

## Set up

Paste this into your coding agent.

```text
Set up https://github.com/1337isnot1337/stratopass using llms.txt
```

Your agent installs StratoPass and checks the connection. You may need to sign in or enable access once.

With a [Codex SSH profile](https://learn.chatgpt.com/docs/environments/cloud-environments#preview-an-app-or-connect-over-ssh) named `codex`, run a command in your cloud checkout.

```sh
stratopass run -w codex -- npm run build
```

StratoPass also works with Colab and other SSH hosts. Support for Claude Code and Gemini is experimental.

<p align="center">
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/llms.txt">Agent setup</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#choose-where-a-program-runs">Providers</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md">CLI reference</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/README.md">Benchmarks</a>
</p>
