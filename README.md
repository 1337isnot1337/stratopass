<p align="center">
  <img src="https://raw.githubusercontent.com/1337isnot1337/stratopass/main/docs/assets/stratopass-wordmark.svg" width="364" alt="StratoPass">
</p>

<p align="center"><strong>Run builds, tests and scripts with your Claude, ChatGPT, Gemini or Grok plan.</strong></p>

<p align="center">
  <a href="https://github.com/1337isnot1337/stratopass/releases/latest"><img src="https://img.shields.io/github/v/release/1337isnot1337/stratopass?style=flat-square&amp;color=187ddc" alt="Latest release"></a>
  <a href="https://github.com/1337isnot1337/stratopass/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/1337isnot1337/stratopass/ci.yml?branch=main&amp;style=flat-square&amp;label=tests" alt="Tests"></a>
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#install"><img src="https://img.shields.io/badge/Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-187ddc?style=flat-square" alt="Linux, macOS and Windows"></a>
</p>

<p align="center">
  <a href="https://itsdavis.com/stratopass/">
    <picture>
      <source media="(prefers-reduced-motion: reduce)" srcset="https://itsdavis.com/stratopass/poster.webp?v=4">
      <img src="https://itsdavis.com/stratopass/StratoPass.webp?v=4" width="900" alt="StratoPass sends a build to Claude Code, tests to Codex Cloud and a script to Google Antigravity. Results return to your laptop.">
    </picture>
  </a><br>
  <a href="https://itsdavis.com/stratopass/">Watch the 16-second demo</a>
</p>

StratoPass lets your coding agent run commands on [Claude Code on the web](https://code.claude.com/docs/en/claude-code-on-the-web), [Codex Cloud](https://learn.chatgpt.com/docs/environments/cloud-environments#vm-specifications), [Google Antigravity](https://antigravity.google/docs/remote-agents/) or [Grok Build Cloud Agents](https://docs.grok.com/build/agents-window/cloud-agent). Your agent gets the output and exit code back while your laptop stays free.

## Set up

Paste this into your coding agent.

```text
Set up https://github.com/1337isnot1337/stratopass using llms.txt
```

Your agent installs StratoPass, guides you through sign-in and checks the connection.

To run tests in a Codex Cloud workspace with SSH enabled, replace `chatgpt` with your account name.

```sh
stratopass run --account chatgpt -- pytest
```

To make StratoPass the default for future sessions, add this to your project’s `AGENTS.md`.

```md
Run builds, tests and other heavy work through StratoPass by default.
Run locally only when the task needs this machine or the cloud VM is
too busy to finish sooner. Follow the project’s limits on local compute.
```

## How it works

1. **Your agent stays on your laptop.** In the example above, `--account chatgpt` selects your saved Codex Cloud connection. StratoPass sends the command after `--` to the VM over SSH.
2. **The VM runs `pytest`** in its own checkout. Use `--cwd` to choose a remote directory. Local edits don’t sync automatically. To test local changes, pass `--file PATH` for each file the command needs. StratoPass runs that job in a temporary directory.
3. **StratoPass returns stdout, stderr and the exit code** to your terminal. If a test fails, your agent can read the traceback and fix the code.

Codex SSH and Gemini’s remote Bash mode run commands without an extra model call. With `codex-agent`, `claude` or `grok`, StratoPass asks a cloud agent to run the command and checks the result it sends back.

StratoPass also works with Colab and other SSH hosts. Support for Claude Code, Gemini and Grok is experimental.

<p align="center">
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/llms.txt">Agent setup</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md#choose-where-a-program-runs">Providers</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/docs/reference.md">CLI reference</a> ·
  <a href="https://github.com/1337isnot1337/stratopass/blob/main/benchmarks/README.md">Benchmarks</a>
</p>

## License

StratoPass is available under the [MIT License](https://github.com/1337isnot1337/stratopass/blob/main/LICENSE).

## GitHub Sponsors

<!-- SPONSORS:START -->
<p align="center">
  <a href="https://variadic.sh">
    <img src="https://avatars.githubusercontent.com/u/348547174?v=4&amp;s=128" width="64" alt="Variadic" /><br />
    <strong>Variadic</strong>
  </a>
</p>

### Supporters

- [@YouKnowChatta](https://github.com/YouKnowChatta)

### Backers

<p align="center">
  <a href="https://github.com/ZachSchlosser" title="@ZachSchlosser"><img src="https://avatars.githubusercontent.com/u/12852571?u=8cfb10ccd52842bba705462f873668c4acdaebd3&amp;v=4&amp;s=72" width="36" height="36" alt="@ZachSchlosser" /></a>
</p>
<!-- SPONSORS:END -->

<p align="center">
  <a href="https://github.com/sponsors/1337isnot1337">
    <img src="https://img.shields.io/badge/Sponsor_on_GitHub-compute_%26_research-805e74?style=flat-square&amp;logo=githubsponsors&amp;logoColor=white&amp;labelColor=514150" alt="Sponsor @1337isnot1337 on GitHub" />
  </a>
</p>
