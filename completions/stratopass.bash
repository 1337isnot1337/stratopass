# Bash completion for stratopass. Never invoke the CLI or a provider on Tab.
_stratopass_input() {
    local piped=$2
    if [[ -z $1 || $1 == - ]]; then
        compopt -o filenames
        mapfile -t COMPREPLY < <(compgen -f -- "$1")
        if (( !piped )); then COMPREPLY+=(-); fi
    else
        compopt -o default
    fi
}

_stratopass() {
    local cur=${COMP_WORDS[COMP_CWORD]} prev=${COMP_WORDS[COMP_CWORD-1]}
    local cmd=${COMP_WORDS[1]} words i state dir id script=0 pending='' provider='' workspace=0
    COMPREPLY=()

    if (( COMP_CWORD == 1 )); then
        words='run submit accounts health prune list stats doctor completion batch wait status result logs cancel collect push pull help -h --help --version'
    elif [[ $cmd == completion && COMP_CWORD -eq 2 ]]; then
        words='bash fish'
    elif [[ $cmd == accounts && COMP_CWORD -eq 2 ]]; then
        words='--json --brief --ready add remove enable disable quota'
    elif [[ $cmd == accounts && ${COMP_WORDS[2]} == quota ]]; then
        if (( COMP_CWORD == 3 )); then
            if [[ $cur == /* || $cur == '~/'* ]]; then
                compopt -o default
                return 0
            fi
            words='off /'
        else
            [[ ${COMP_WORDS[3]} != off ]] || return 0
            words='--lock-dir --pin'
            for ((i = 4; i < COMP_CWORD; ++i)); do
                case ${COMP_WORDS[i]} in
                    --pin) words=${words/--pin/} ;;
                    --lock-dir)
                        words=${words/--lock-dir/}
                        if (( ++i == COMP_CWORD )); then
                            case $cur in
                                '') COMPREPLY=(/); compopt -o nospace ;;
                                /*|'~/'*) compopt -o dirnames ;;
                            esac
                            return 0
                        fi
                        ;;
                    *) return 0 ;;
                esac
            done
        fi
    else
        case $cmd in
            run|submit|accounts)
                local start=2 have_bin=0 have_env=0 have_launcher=0 have_input=0 have_files=0 have_list=0 cached=0 piped=0 wait_slot=0 check_git=0 limit='' run_format=''
                if [[ $cmd == accounts ]]; then
                    # Only "accounts add NAME" takes options after the name.
                    [[ ${COMP_WORDS[2]} == add && COMP_CWORD -ge 4 ]] || return 0
                    start=4
                fi
                for ((i = start; i < COMP_CWORD; ++i)); do
                    if [[ -n $pending ]]; then
                        case $pending in
                            --provider) provider=${COMP_WORDS[i]} ;;
                            --launcher-dir) have_launcher=1 ;;
                            --profile|--account) provider=$pending ;;
                            --bin) have_bin=1 ;;
                            --env) have_env=1 ;;
                            --capture|--tail) limit=$pending ;;
                            -w|--workspace) workspace=1 ;;
                            --script|--python|--stdin)
                                if [[ $pending == --stdin ]]; then have_input=1; else script=1; fi
                                if [[ ${COMP_WORDS[i]} == - ]]; then piped=1; fi
                                ;;
                            --cache) cached=1 ;;
                            --file) have_files=1 ;;
                            --files0-from) have_files=1; have_list=1 ;;
                            --wait-slot) wait_slot=1 ;;
                        esac
                        # Bash splits values such as URLs and NAME=VALUE at : and =.
                        while (( i + 1 <= COMP_CWORD )) && [[ ${COMP_WORDS[i+1]} == [:=]* && -z ${COMP_WORDS[i+1]//[:=]/} ]]; do
                            ((i++))
                            if (( i + 1 <= COMP_CWORD )) && [[ -n ${COMP_WORDS[i+1]} ]]; then ((i++)); fi
                            (( i < COMP_CWORD )) || break
                        done
                        (( i < COMP_CWORD )) || break
                        pending=''
                    elif [[ ${COMP_WORDS[i]} == -- ]]; then
                        [[ $cmd != accounts ]] || return 0
                        if (( !script && COMP_CWORD == i + 1 )); then
                            mapfile -t COMPREPLY < <(compgen -c -- "$cur")
                        else
                            compopt -o default
                        fi
                        return 0
                    elif [[ ${COMP_WORDS[i]} == --check-git ]]; then
                        check_git=1
                    elif [[ ${COMP_WORDS[i]} =~ ^--(json|dry-run|brief|require-complete)$ ]]; then
                        run_format=${COMP_WORDS[i]}
                    else
                        pending=${COMP_WORDS[i]}
                    fi
                done
                case $pending in
                    --provider)
                        if [[ $limit == --capture ]]; then
                            words='codex ssh'
                        elif (( cached )); then
                            words='codex ssh'
                            (( workspace )) || words+=' local'
                        elif (( have_env )); then
                            words='codex-agent grok'
                        else
                            words='codex ssh dock raft gemini colab-ssh'
                            if (( !workspace )); then
                                words+=' colab codex-agent claude grok'
                                [[ $cmd == accounts ]] || words+=' local'
                            fi
                        fi
                        ;;
                    -w|--workspace|--profile|--account|--env|--timeout|--wait-slot|--tail|--capture|--cache) return 0 ;;
                    --cwd|--launcher-dir) compopt -o dirnames; return 0 ;;
                    --pass-env)
                        mapfile -t COMPREPLY < <(compgen -A export -- "$cur")
                        return 0
                        ;;
                    --bin) compopt -o default; return 0 ;;
                    --file)
                        _stratopass_input "$cur" 1
                        return 0
                        ;;
                    --script|--python|--stdin|--files0-from)
                        _stratopass_input "$cur" "$piped"
                        return 0
                        ;;
                    *)
                        if [[ $cmd == accounts ]]; then
                            words=''
                            [[ -n $provider ]] || words+=' --provider'
                            (( have_bin )) || words+=' --bin'
                            [[ $provider == codex-agent || $provider == grok ]] && (( !have_env )) && words+=' --env'
                            [[ $provider == gemini ]] && (( !have_launcher )) && words+=' --launcher-dir'
                        else
                            words='--timeout --cwd --pass-env --'
                            [[ $run_format == --brief || $run_format == --require-complete ]] || words+=' --json --dry-run'
                            [[ $cmd == run && -z $run_format ]] && words+=' --brief --require-complete'
                            if (( !script && !have_files && !cached && !have_env )); then
                                case ${provider:-codex} in
                                    codex|ssh|local|--account|--profile) words+=' --cache' ;;
                                esac
                            fi
                            (( check_git || have_files )) || [[ $provider == local || $provider == claude ]] || words+=' --check-git'
                            (( cached || script || have_input || check_git )) || words+=' --file'
                            (( cached || script || have_input || have_list || check_git )) || words+=' --files0-from'
                            (( cached || script || have_files )) || words+=' --script --python'
                            (( have_input || have_files )) || words+=' --stdin'
                            if (( !workspace && !wait_slot )) && [[ -z $provider || $provider == --account ]]; then
                                words+=' --wait-slot'
                            fi
                            if [[ -z $provider ]]; then
                                (( wait_slot )) || words+=' --provider --profile'
                                (( workspace )) || words+=' --account'
                            fi
                            if [[ -z $limit ]]; then
                                words+=' --tail'
                                if [[ ${provider:-codex} == codex || $provider == ssh ]] && (( !have_env )); then
                                    words+=' --capture'
                                fi
                            fi
                            if [[ $provider == codex-agent || $provider == grok ]] && (( !have_env )); then
                                words+=' --env'
                            fi
                        fi
                        case ${provider:-codex} in
                            --account|colab|codex-agent|claude|grok|local) ;;
                            *)
                                (( workspace || have_env || wait_slot )) || words+=' -w --workspace'
                                ;;
                        esac
                        ;;
                esac
                ;;
            push|pull)
                case ${COMP_WORDS[1]}:$COMP_CWORD in
                    *:2) words='-w --account' ;;
                    push:4|pull:5)
                        # Only the push source and pull destination are local.
                        [[ ${COMP_WORDS[2]} == -w || ${COMP_WORDS[2]} == --account ]] || return 0
                        compopt -o default
                        return 0
                        ;;
                    *) return 0 ;;
                esac
                ;;
            batch)
                if (( COMP_CWORD == 2 )); then
                    compopt -o default
                    return 0
                elif (( COMP_CWORD > 3 )) && [[ $prev == --jobs ]]; then
                    words='1 2 3 4 5 6 7 8 9 10'
                else
                    words='--jobs --one-per-account --json --dry-run --check --brief'
                    for ((i = 3; i < COMP_CWORD; ++i)); do
                        case ${COMP_WORDS[i]} in
                            --jobs) words=${words/--jobs/} ;;
                            --one-per-account) words=${words/--one-per-account/} ;;
                            --check|--brief) words=${words%%--json*} ;;
                            --dry-run|--json) words=${words%%--check*} ;;
                        esac
                    done
                fi
                ;;
            health|stats|list|prune)
                case $cmd in
                    health) words='--brief --json --since --account --provider' ;;
                    stats) words='--by-account --timings --json --since --account --provider' ;;
                    list) words='--brief --json --limit --account --state --provider --truncated' ;;
                    prune) words='--older-than --apply --json' ;;
                esac
                local opt
                for ((i = 2; i < COMP_CWORD; ++i)); do
                    opt=${COMP_WORDS[i]}
                    case $opt in
                        --json) words=${words/--brief/} ;;
                        --brief) words=${words/--json/} ;;
                        --apply) ;;
                        --truncated) [[ $cmd == list ]] || return 0 ;;
                        --by-account|--timings) [[ $cmd == stats ]] || return 0 ;;
                        --provider)
                            [[ $cmd != prune ]] || return 0
                            if (( ++i >= COMP_CWORD )); then
                                words='codex ssh dock raft gemini colab-ssh colab codex-agent claude grok local'
                                break
                            fi
                            ;;
                        --state)
                            if (( ++i >= COMP_CWORD )); then
                                words='queued submitting running done failed unknown blocked awaiting_receipt cancelled'
                                break
                            fi
                            ;;
                        --since|--account|--limit|--older-than) (( ++i < COMP_CWORD )) || return 0 ;;
                        *) return 0 ;;
                    esac
                    words=${words/$opt/}
                done
                ;;
            doctor)
                (( COMP_CWORD == 2 )) || return 0
                words='--json'
                ;;
            wait|status|result|logs|cancel|collect)
                if (( COMP_CWORD == 2 )) || [[ $cmd == status || $cmd == wait ]]; then
                    local -A selected=()
                    local count=$((COMP_CWORD - 2))
                    (( count <= 256 )) || return 0
                    if [[ $cmd == status || $cmd == wait ]]; then
                        (( ${#COMP_WORDS[@]} <= COMP_CWORD + 1 )) || return 0
                    fi
                    for ((i = 2; i < COMP_CWORD; ++i)); do
                        id=${COMP_WORDS[i]}
                        [[ $id =~ ^[0-9a-f]{16}$ ]] || return 0
                        [[ -z ${selected[$id]+x} ]] || return 0
                        selected[$id]=1
                    done
                    if (( count )); then
                        words='--brief'
                        if (( count == 1 )); then
                            words+=' --json'
                            [[ $cmd != wait ]] || words+=' --tail --require-complete'
                        fi
                        mapfile -t COMPREPLY < <(compgen -W "$words" -- "$cur")
                    fi
                    (( count < 256 )) && [[ $cur =~ ^[0-9a-f]{0,16}$ ]] || return 0
                    state=${STRATO_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/stratopass}
                    while IFS= read -r dir; do
                        id=${dir##*/}
                        [[ $id =~ ^[0-9a-f]{16}$ ]] || continue
                        [[ -z ${selected[$id]+x} ]] || continue
                        COMPREPLY+=("$id")
                    done < <(compgen -d -- "$state/jobs/$cur")
                    return 0
                elif [[ ${COMP_WORDS[1]} == collect && COMP_CWORD -eq 3 ]]; then
                    # A receipt can also come from standard input.
                    _stratopass_input "$cur" 0
                    return 0
                fi
                if [[ ${COMP_WORDS[1]} == collect ]]; then
                    (( COMP_CWORD == 4 )) || return 0
                else
                    (( COMP_CWORD == 3 )) || return 0
                fi
                words='--json'
                case $cmd in
                    logs|result)
                        [[ $prev =~ ^[0-9a-f]{16}$ && ${#COMP_WORDS[@]} -le 4 ]] || return 0
                        words+=' --tail'
                        [[ $cmd != result ]] || words+=' --brief --require-complete --save-stdout'
                        ;;
                esac
                ;;
            *) return 0 ;;
        esac
    fi
    mapfile -t COMPREPLY < <(compgen -W "$words" -- "$cur")
}
complete -F _stratopass stratopass
