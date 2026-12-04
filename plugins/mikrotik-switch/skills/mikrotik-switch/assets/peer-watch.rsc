# Template: replace the documentation address/label. Creates one DISABLED observer.
{
    :if ([:len [/tool/netwatch/find where name="peer-a-icmp"]] > 0) do={ :error "Watch already exists; compare it before reuse" }
    /tool/netwatch/add name="peer-a-icmp" host=192.0.2.31 disabled=yes type=icmp \
        interval=30s timeout=2s packet-count=4 packet-interval=250ms \
        thr-loss-percent=90% thr-avg=5s thr-max=5s thr-jitter=5s thr-stdev=5s \
        startup-delay=1m start-delay=5s ignore-initial-up=yes ignore-initial-down=no \
        down-script={
            :log warning ("switch-watch: switch cannot reach peer-a by ICMP; received=" . $"response-count" . "/" . $"sent-count")
        } up-script={
            :log info "switch-watch: switch can reach peer-a by ICMP again"
        }
}
