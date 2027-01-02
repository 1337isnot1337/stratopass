function __stratopass_command
    set -l words (commandline -opc)
    set -q words[2]; and contains -- $words[2] $argv; and not contains -- -- $words
end

function __stratopass_job_ids
    # Only read local directory names. Checking a job's status can contact a provider.
    set -l prefix (commandline -ct)
    string match -qr '^[0-9a-f]{0,16}$' -- "$prefix"; or return
    set -l state "$STRATO_STATE"
    if test -z "$state"
        set -l base "$XDG_STATE_HOME"
        test -n "$base"; or set base "$HOME/.local/state"
        set state "$base/stratopass"
    end
    set -l jobs "$state"/jobs/"$prefix"*/
    set -l selected (commandline -opc)[3..-1]
    for id in (string replace -rf '^.*/([0-9a-f]{16})/$' '$1' -- $jobs)
        contains -- "$id" $selected; or echo "$id"
    end
end

function __stratopass_group
    set -l ids (commandline -opc)[3..-1]
    test (count $ids) -ge $argv[1]; and test (count $ids) -le $argv[2]; or return 1
    set -l selected
    for id in $ids
        string match -qr '^[0-9a-f]{16}$' -- "$id"; or return 1
        contains -- "$id" $selected; and return 1
        set -a selected "$id"
    end
    return 0
end

complete -c stratopass -f
set -l top 'test (count (commandline -opc)) -eq 1'
complete -c stratopass -n "$top" -a help -d 'Show help'
complete -c stratopass -n "$top" -s h -l help -d 'Show help'
complete -c stratopass -n "$top" -l version -d 'Show the version'
complete -c stratopass -n "$top" -a run -d 'Run a job and wait for it'
complete -c stratopass -n "$top" -a submit -d 'Start a detached job'
complete -c stratopass -n "$top" -a accounts -d 'List or manage accounts'
complete -c stratopass -n "$top" -a health -d 'Show recent provider and account health'
complete -c stratopass -n "$top" -a prune -d 'Preview or remove old job logs'
complete -c stratopass -n "$top" -a list -d 'List jobs'
complete -c stratopass -n "$top" -a stats -d 'Show provider statistics'
complete -c stratopass -n "$top" -a doctor -d 'Check provider setup'
complete -c stratopass -n "$top" -a completion -d 'Print the shell completion script'
complete -c stratopass -n '__stratopass_command completion; and test (count (commandline -opc)) -eq 2' -a 'bash fish'
complete -c stratopass -n "$top" -a batch -d 'Run jobs from a JSON file'
complete -c stratopass -n "$top" -a wait -d 'Wait for a job'
complete -c stratopass -n "$top" -a status -d 'Check job status'
complete -c stratopass -n "$top" -a result -d 'Show a job result'
complete -c stratopass -n "$top" -a logs -d 'Show job logs'
complete -c stratopass -n "$top" -a cancel -d 'Cancel a job'
complete -c stratopass -n "$top" -a collect -d 'Import a job receipt from a file or standard input'
complete -c stratopass -n "$top" -a push -d 'Copy a local file to a workspace'
complete -c stratopass -n "$top" -a pull -d 'Copy a workspace file to a local path'

# Complete only the local side of each transfer.
set -l transfer '__stratopass_command push pull; and test (count (commandline -opc)) -eq 2'
complete -c stratopass -n "$transfer" -s w -x -d 'Workspace alias'
complete -c stratopass -n "$transfer" -l account -x -d 'SSH or Codex account name'
complete -c stratopass -n '__stratopass_command push; and test (count (commandline -opc)) -eq 4; and contains -- (commandline -opc)[3] -w --account' -F
complete -c stratopass -n '__stratopass_command pull; and test (count (commandline -opc)) -eq 5; and contains -- (commandline -opc)[3] -w --account' -F

# Consume complete option/value pairs so a path named "claude" or "-w"
# cannot change the available providers. Leave a pending option completable.
function __stratopass_options
    set -l words (commandline -opc)
    set -l command $words[2]
    if test "$command" = accounts
        set words $words[5..-1]
    else
        set words $words[3..-1]
    end
    set -l provider ''
    set -l used
    while test (count $words) -ge 2
        switch $words[1]
            case --check-git
                set -a used check-git file file-list
                set -e words[1]
                continue
            case --json --dry-run --brief --require-complete
                set -e words[1]
                continue
            case --provider
                set provider "$words[2]"
            case --profile --account
                set provider "$words[1]"
            case -w --workspace
                set -a used workspace
            case --bin
                set -a used bin
            case --launcher-dir
                set -a used launcher-dir
            case --cache
                set -a used cache source file file-list
            case --file --files0-from
                set -a used source stdin cache check-git
                test "$words[1]" = --files0-from; and set -a used file-list
            case --script --python --stdin
                set -a used file file-list
                if test "$words[1]" = --stdin
                    set -a used stdin
                else
                    set -a used source cache script
                end
                test "$words[2]" = -; and set -a used pipe
            case --wait-slot
                set -a used wait-slot selector
            case --env
                set -a used env
            case --capture
                set -a used capture
            case --tail
                set -a used tail
        end
        set -e words[1..2]
    end
    contains -- "$argv[1]" $used; and return 1
    switch "$argv[1]"
        case selector
            test -z "$provider"
        case account
            test -z "$provider"; and not contains -- workspace $used
        case workspace
            not contains -- wait-slot $used; and not contains -- env $used; and not contains -- "$provider" --account colab codex-agent claude grok local
        case env
            contains -- "$provider" codex-agent grok
        case cache
            not contains -- env $used; and contains -- "$provider" '' codex ssh local --account --profile
        case capture
            # Without a selector the provider defaults to Codex over SSH.
            not contains -- tail $used; and not contains -- env $used; and contains -- "$provider" '' codex ssh
        case check-git
            not contains -- "$provider" local claude
        case launcher-dir
            test "$provider" = gemini
        case tail
            not contains -- capture $used
        case wait-slot
            not contains -- workspace $used; and contains -- "$provider" '' --account
        case pipe
            echo -
        case bin script source stdin file file-list
            return 0
        case providers
            if contains -- env $used
                printf '%s\n' codex-agent grok
            else if contains -- capture $used
                printf '%s\n' codex ssh
            else if contains -- cache $used
                printf '%s\n' codex ssh
                contains -- workspace $used; or echo local
            else
                printf '%s\n' codex ssh dock raft gemini colab-ssh
                if not contains -- workspace $used
                    printf '%s\n' colab codex-agent claude grok
                    test "$command" = accounts; or echo local
                end
            end
    end
end

set -l run '__stratopass_command run submit'
set -l provider "$run; and __stratopass_options selector"
complete -c stratopass -n "$provider" -l provider -x -a '(__stratopass_options providers)' -d 'Execution provider'
complete -c stratopass -n "$run; and __stratopass_options workspace" -s w -l workspace -x -d 'Provider workspace'
complete -c stratopass -n "$provider" -l profile -x -d 'Configuration profile'
complete -c stratopass -n "$run; and __stratopass_options account" -l account -x -d 'Account name'
complete -c stratopass -n "$run; and __stratopass_options env" -l env -x -d 'Codex or Grok agent environment'
complete -c stratopass -n "$run; and __stratopass_options cache" -l cache -x -d 'Cache a build directory with rclone (REMOTE:KEY:DIR)'
complete -c stratopass -n "$run; and __stratopass_options capture" -l capture -x -d 'Limit SSH output capture in bytes'
complete -c stratopass -n "$run" -l pass-env -x -a '(set -xn)' -d 'Copy or set an environment variable (NAME or NAME=VALUE)'
complete -c stratopass -n "$run; and __stratopass_options check-git" -l check-git -d 'Warn if the remote checkout lacks local changes'
complete -c stratopass -n "$run" -l timeout -x -d 'Timeout in seconds'
complete -c stratopass -n "$run; and __stratopass_options tail" -l tail -x -d 'Bytes to retain per output stream'
complete -c stratopass -n "$run" -l cwd -x -a '(__fish_complete_directories)' -d 'Working directory'
complete -c stratopass -n "$run; and __stratopass_options wait-slot" -l wait-slot -x -d 'Seconds to wait for an account slot'
set -l source_file "$run; and __stratopass_options source"
complete -c stratopass -n "$source_file" -l script -rF -a '(__stratopass_options pipe)' -d 'Shell script file or - for stdin'
complete -c stratopass -n "$source_file" -l python -rF -a '(__stratopass_options pipe)' -d 'Python 3 script file or - for stdin'
complete -c stratopass -n "$run; and __stratopass_options file-list" -l files0-from -rF -a '-' -d 'Read NUL-terminated file paths from a file or stdin'
complete -c stratopass -n "$run; and __stratopass_options file" -l file -rF -d 'Copy a relative file into a temporary directory'
complete -c stratopass -n "$run; and __stratopass_options stdin" -l stdin -rF -a '(__stratopass_options pipe)' -d 'Binary input file or - for stdin'
complete -c stratopass -n "$run" -a -- -d 'Pass the program and arguments'
set -l output_mode 'not string match -qr "^--(brief|require-complete)\$" -- (commandline -opc)'
complete -c stratopass -n "__stratopass_command run submit stats doctor; and $output_mode" -l json -d 'Print JSON'
complete -c stratopass -n "$run; and $output_mode" -l dry-run -d 'Validate without running'
set -l run_output '__stratopass_command run; and not string match -qr "^--(brief|require-complete|json|dry-run)\$" -- (commandline -opc)'
complete -c stratopass -n "$run_output" -l brief -d 'Print job ID, state and exit code without logs'
complete -c stratopass -n "$run_output" -l require-complete -d 'Reject incomplete output before printing'

set -l accounts '__stratopass_command accounts; and test (count (commandline -opc)) -eq 2'
complete -c stratopass -n "$accounts" -l json -d 'Print accounts as JSON'
complete -c stratopass -n "$accounts" -l brief -d 'Print a short account summary'
complete -c stratopass -n "$accounts" -l ready -d 'Show only ready accounts'
complete -c stratopass -n "$accounts" -a add -d 'Add a named account'
complete -c stratopass -n "$accounts" -a remove -d 'Remove a named account'
complete -c stratopass -n "$accounts" -a enable -d 'Enable a named account'
complete -c stratopass -n "$accounts" -a disable -d 'Disable a named account'
complete -c stratopass -n "$accounts" -a quota -d 'Configure account quota checks'
set -l quota '__stratopass_command accounts; and test (count (commandline -opc)) -eq 3; and test (commandline -opc)[3] = quota'
complete -c stratopass -n "$quota" -a off -d 'Disable quota checks'
complete -c stratopass -n "$quota" -a / -d 'Absolute path to the quota executable'
complete -c stratopass -n "$quota; and string match -qr '^~?/' -- (commandline -ct)" -F

function __stratopass_lock_dir
    set -l token (commandline -ct)
    if test -z "$token"
        echo /
    else if string match -qr '^~?/' -- "$token"
        __fish_complete_directories
    end
end

set -l quota_options '__stratopass_command accounts; and test (count (commandline -opc)) -ge 4; and test (commandline -opc)[3] = quota; and test (commandline -opc)[4] != off'
complete -c stratopass -n "$quota_options; and not contains -- --pin (commandline -opc)" -l pin -d 'Pin the identity of each configured account'
complete -c stratopass -n "$quota_options; and not contains -- --lock-dir (commandline -opc)[5..-2]" -l lock-dir -x -a '(__stratopass_lock_dir)' -d 'Absolute directory for account locks'

set -l add '__stratopass_command accounts; and test (count (commandline -opc)) -ge 4; and test (commandline -opc)[3] = add'
complete -c stratopass -n "$add; and __stratopass_options selector" -l provider -x -a '(__stratopass_options providers)' -d 'Account provider'
complete -c stratopass -n "$add; and __stratopass_options bin" -l bin -rF -d 'Provider executable'
complete -c stratopass -n "$add; and __stratopass_options env" -l env -x -d 'Codex or Grok agent environment'
complete -c stratopass -n "$add; and __stratopass_options launcher-dir" -l launcher-dir -x -a '(__fish_complete_directories)' -d 'Private Gemini launcher directory'
complete -c stratopass -n "$add; and __stratopass_options workspace" -s w -l workspace -x -d 'Provider workspace'

complete -c stratopass -n '__stratopass_command list health prune; and not contains -- --json (commandline -opc); and not contains -- --brief (commandline -opc)' -l json -d 'Print JSON'
complete -c stratopass -n '__stratopass_command health; and not contains -- --json (commandline -opc); and not contains -- --brief (commandline -opc)' -l brief -d 'Print job totals on one line'
complete -c stratopass -n '__stratopass_command list; and not contains -- --limit (commandline -opc)[3..-2]' -l limit -x -d 'Maximum number of jobs to list'
complete -c stratopass -n '__stratopass_command list; and not contains -- --json (commandline -opc); and not contains -- --brief (commandline -opc)' -l brief -d 'Print job IDs with compact statuses'
complete -c stratopass -n '__stratopass_command list; and not contains -- --truncated (commandline -opc)' -l truncated -d 'Show jobs with dropped output bytes'
complete -c stratopass -n '__stratopass_command list; and not contains -- --state (commandline -opc)[3..-2]' -l state -x -a 'queued submitting running done failed unknown blocked awaiting_receipt cancelled' -d 'Filter jobs by state'
complete -c stratopass -n '__stratopass_command list health stats; and not contains -- --provider (commandline -opc)[3..-2]' -l provider -x -a '(__stratopass_options providers)' -d 'Filter jobs by recorded provider'
complete -c stratopass -n '__stratopass_command list health stats; and not contains -- --account (commandline -opc)[3..-2]' -l account -x -d 'Filter jobs by recorded account name'
complete -c stratopass -n '__stratopass_command stats; and not contains -- --by-account (commandline -opc)[3..-1]' -l by-account -d 'Group job statistics by saved account name'
complete -c stratopass -n '__stratopass_command stats; and not contains -- --timings (commandline -opc)[3..-1]' -l timings -d 'Show p50 and p95 start delays, runtimes and slot waits'
complete -c stratopass -n '__stratopass_command health stats; and not contains -- --since (commandline -opc)[3..-2]' -l since -x -d 'Look back this many seconds'
complete -c stratopass -n '__stratopass_command prune; and not contains -- --older-than (commandline -opc)[3..-2]' -l older-than -x -d 'Minimum job age in seconds'
complete -c stratopass -n '__stratopass_command prune; and not contains -- --apply (commandline -opc)' -l apply -d 'Delete the selected logs'

complete -c stratopass -n '__stratopass_command batch; and test (count (commandline -opc)) -eq 2' -F
set -l batch '__stratopass_command batch; and test (count (commandline -opc)) -ge 3'
complete -c stratopass -n "$batch; and not contains -- --jobs (commandline -opc)[4..-2]" -l jobs -x -a '1 2 3 4 5 6 7 8 9 10' -d 'Maximum concurrent jobs'
complete -c stratopass -n "$batch; and not contains -- --one-per-account (commandline -opc)[4..-1]" -l one-per-account -d 'Run one job at a time per account'
set -l batch_output "$batch; and not contains -- --check (commandline -opc)[4..-1]; and not contains -- --brief (commandline -opc)[4..-1]"
complete -c stratopass -n "$batch_output" -l json -d 'Print JSON'
complete -c stratopass -n "$batch_output" -l dry-run -d 'Validate without running'
set -l batch_exclusive "$batch_output; and not contains -- --dry-run (commandline -opc)[4..-1]; and not contains -- --json (commandline -opc)[4..-1]"
complete -c stratopass -n "$batch_exclusive" -l brief -d 'Print one job ID, state and exit code per row'
complete -c stratopass -n "$batch_exclusive" -l check -d 'Validate offline and print the planned count'

set -l job '__stratopass_command wait status result logs cancel collect'
complete -c stratopass -n "$job; and test (count (commandline -opc)) -eq 2" -a '(__stratopass_job_ids)' -d 'Job ID'
set -l group '__stratopass_command status wait; and __stratopass_group'
complete -c stratopass -n "$group 1 255" -a '(__stratopass_job_ids)' -d 'Job ID'
complete -c stratopass -n "$group 2 256" -l brief -d 'Print job states and exit codes in order'
complete -c stratopass -n '__stratopass_command collect; and test (count (commandline -opc)) -eq 3' -F -a '-' -d 'Read receipt from standard input'
complete -c stratopass -n '__stratopass_command collect; and test (count (commandline -opc)) -eq 4' -l json -d 'Print JSON'
set -l after_id "test (count (commandline -opc)) -eq 3; and string match -qr '^[0-9a-f]{16}\$' -- (commandline -opc)[3]"
complete -c stratopass -n "__stratopass_command status cancel; and $after_id" -l json -d 'Print JSON'
complete -c stratopass -n "__stratopass_command status wait result; and $after_id" -l brief -d 'Print job state and exit code without logs'
set -l logs "__stratopass_command logs wait result; and $after_id"
complete -c stratopass -n "$logs" -l json -d 'Print JSON'
complete -c stratopass -n "$logs; and __stratopass_command result wait" -l require-complete -d 'Reject incomplete saved output'
complete -c stratopass -n "$logs; and __stratopass_command result" -l save-stdout -x -d 'Save complete stdout to a new file after success'
complete -c stratopass -n "$logs" -l tail -x -d 'Replay the last N bytes of each stream (0 to 1048576)'

# Avoid invoking completions for the wrapped program, which may query a provider.
function __stratopass_program
    set -l words (commandline -opc)
    if test (contains -i -- -- $words) -eq (count $words); and __stratopass_options script
        __fish_complete_command
    end
end

complete -c stratopass -n 'contains -- (commandline -opc)[2] run submit; and contains -- -- (commandline -opc)' -F -a '(__stratopass_program)'
