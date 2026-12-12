#!/usr/bin/env bash
# Run on a shared GPU machine by the minifleet router, over ssh, every second or so. Prints:
#   flag=1|0                  is the owner's switch file present ($MINIFLEET_FLAG, default ~/.minifleet-ok)
#   gpu=UTIL,FREE_MIB         GPU utilization in % and free memory
#   foreign=PID,MIB,COMMAND   one line per LIVE compute process that is not ours
# "Ours" means the command line contains $MINIFLEET_OWN (default ~/llm/), the folder the model server runs from.
# A process that is <defunct> cannot use the GPU, so it is ignored: a model server that was just stopped stays listed
# for a moment, and counting it would make the machine look busy for no reason.
OWN="${MINIFLEET_OWN:-$HOME/llm/}"
FLAG="${MINIFLEET_FLAG:-$HOME/.minifleet-ok}"
[ -e "$FLAG" ] && echo flag=1 || echo flag=0
nvidia-smi --query-gpu=utilization.gpu,memory.free --format=csv,noheader,nounits | tr -d ' ' | sed 's/^/gpu=/'
nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits | tr -d ' ' | while IFS=, read -r pid mem; do
  [ -z "$pid" ] && continue
  cmd=$(ps -o args= -p "$pid" 2>/dev/null | cut -c1-90)
  case "$cmd" in
    *"$OWN"* | *"<defunct>"*) ;;
    *) echo "foreign=$pid,$mem,$cmd" ;;
  esac
done
