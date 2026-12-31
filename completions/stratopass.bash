# Bash completion for stratopass. Never invoke the CLI or a provider on Tab.
_stratopass() {
    local cur=${COMP_WORDS[COMP_CWORD]} prev=${COMP_WORDS[COMP_CWORD-1]}
    local words i state dir id script=0 pending='' provider='' workspace=0
    COMPREPLY=()

    if (( COMP_CWORD == 1 )); then
        words='run submit list stats doctor batch wait status result logs cancel collect push pull help -h --help --version'
    else
        case ${COMP_WORDS[1]} in
            run|submit)
                for ((i = 2; i < COMP_CWORD; ++i)); do
                    if [[ -n $pending ]]; then
                        case $pending in
                            --provider) provider=${COMP_WORDS[i]} ;;
                            --profile) provider=profile ;;
                            -w|--workspace) workspace=1 ;;
                            --script) script=1 ;;
                        esac
                        pending=''
                    elif [[ ${COMP_WORDS[i]} == -- ]]; then
                        if (( !script && COMP_CWORD == i + 1 )); then
                            mapfile -t COMPREPLY < <(compgen -c -- "$cur")
                        else
                            compopt -o default
                        fi
                        return 0
                    elif [[ ${COMP_WORDS[i]} != --json && ${COMP_WORDS[i]} != --dry-run ]]; then
                        pending=${COMP_WORDS[i]}
                    fi
                done
                case $pending in
                    --provider)
                        words='codex ssh dock raft gemini colab-ssh'
                        if (( !workspace )); then
                            words+=' colab codex-agent claude local'
                        fi
                        ;;
                    -w|--workspace|--profile|--timeout|--tail) return 0 ;;
                    --cwd) compopt -o dirnames; return 0 ;;
                    --script) compopt -o default; return 0 ;;
                    *)
                        words='--timeout --tail --cwd --script --json --dry-run --'
                        [[ -n $provider ]] || words+=" --provider --profile"
                        case ${provider:-codex} in
                            colab|codex-agent|claude|local) ;;
                            *) (( workspace )) || words+=" -w --workspace" ;;
                        esac
                        ;;
                esac
                ;;
            push|pull)
                case ${COMP_WORDS[1]}:$COMP_CWORD in
                    *:2) words='-w' ;;
                    push:4|pull:5)
                        # Only the push source and pull destination are local.
                        [[ ${COMP_WORDS[2]} == -w ]] || return 0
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
                    words='--jobs --json --dry-run'
                    for ((i = 3; i < COMP_CWORD; ++i)); do
                        if [[ ${COMP_WORDS[i]} == --jobs ]]; then
                            words='--json --dry-run'
                        fi
                    done
                fi
                ;;
            doctor|list|stats)
                (( COMP_CWORD == 2 )) || return 0
                words='--json'
                ;;
            wait|status|result|logs|cancel|collect)
                if (( COMP_CWORD == 2 )); then
                    [[ $cur =~ ^[0-9a-f]{0,16}$ ]] || return 0
                    state=${STRATO_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/stratopass}
                    while IFS= read -r dir; do
                        id=${dir##*/}
                        [[ $id =~ ^[0-9a-f]{16}$ ]] && COMPREPLY+=("$id")
                    done < <(compgen -d -- "$state/jobs/$cur")
                    return 0
                elif [[ ${COMP_WORDS[1]} == collect && COMP_CWORD -eq 3 ]]; then
                    # A receipt can also come from standard input.
                    if [[ -z $cur || $cur == - ]]; then
                        compopt -o filenames
                        mapfile -t COMPREPLY < <(compgen -f -- "$cur")
                        COMPREPLY+=(-)
                    else
                        compopt -o default
                    fi
                    return 0
                fi
                if [[ ${COMP_WORDS[1]} == collect ]]; then
                    (( COMP_CWORD == 4 )) || return 0
                else
                    (( COMP_CWORD == 3 )) || return 0
                fi
                words='--json'
                ;;
            *) return 0 ;;
        esac
    fi
    mapfile -t COMPREPLY < <(compgen -W "$words" -- "$cur")
}
complete -F _stratopass stratopass
