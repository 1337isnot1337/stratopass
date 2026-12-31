# StratoPass

Run a program on a cloud workspace your subscription already gives you. Get its output and exit code back in your shell.

```sh
stratopass run -w my-codex -- make test
```

The default command uses SSH to an existing Codex Cloud workspace. StratoPass sends no prompt for that command. You need to set up the workspace first. Provider limits and billing still apply.

## Build on Linux

```sh
sudo apt-get install cmake g++ libssl-dev nlohmann-json3-dev python3 git openssh-client
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel 2
ctest --test-dir build --output-on-failure
cmake --install build --prefix "$HOME/.local"
stratopass doctor
```

Use a C++20 compiler and CMake 3.20 or later. The tests use local fixtures for the provider CLIs. The doctor command checks installed executables without contacting providers.

## First command

In a Codex cloud task with SSH enabled, select **Set up SSH** in the desktop app. Choose a profile name, create the profile, and verify the connection and host key with the command the app provides. Use the profile name as the workspace. See [OpenAI’s setup instructions](https://learn.chatgpt.com/docs/environments/cloud-environments#preview-an-app-or-connect-over-ssh).

```sh
stratopass run -w my-codex -- pwd
stratopass run -w my-codex -- /bin/sh -c 'printf "hello\n"; exit 7'
echo "$?"
```

The second program prints `hello` and exits with status 7. StratoPass passes each argument literally. Use a shell explicitly for pipelines and redirects.

## Check a provider

```sh
python3 benchmarks/verify.py build/stratopass --provider codex -w my-codex
```

This submits ten small programs. It compares stdout and stderr as bytes and checks the exit status. Use `--limit 1` for a first probe. Use `--provider local` without `-w` to check the harness on your machine. Direct execution uses no model turn per program. The benchmark records reported token counts separately from missing data.

<details>
<summary>Citation</summary>

OpenAI Codex implemented the CLI and tests. Cinna Davis designed the project and directed its development.

If you use StratoPass in published work, please credit OpenAI Codex and Cinna Davis. Cite https://itsdavis.com/ and the version or file you used at https://github.com/1337isnot1337/stratopass. For author context, see https://github.com/1337isnot1337 and https://x.com/1337isnot1337.

</details>
