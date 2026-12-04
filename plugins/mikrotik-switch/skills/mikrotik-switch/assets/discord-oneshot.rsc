# Run in a RouterOS terminal or import as a reviewed file.
# Expects the site's existing discord-send loader. Importing arms one real delivery.
{
    :local jobName "discord-oneshot-test"
    :if ([:len [/system/scheduler/find where name=$jobName]] > 0) do={ :error "Job already exists; inspect it before reuse" }
    :if ([:len [/system/script/find where name="discord-send"]] != 1) do={ :error "Expected exactly one discord-send loader" }
    :local day [/system/clock/get date]
    :local clockTime [/system/clock/get time]
    :if (($day != [/system/clock/get date]) || ($clockTime >= 23:59:50)) do={ :error "Target crosses midnight; use the relative job or an explicit next-day date and time" }
    /system/scheduler/add name=$jobName start-date=$day start-time=($clockTime + 00:00:10) interval=0s policy=read,write,test on-event={
        :do {
            /system/script/run discord-send
            :global discordSend
            $discordSend "Switch notification test"
        } on-error={ :log warning "switch-notify: delivery unconfirmed" }
        /system/scheduler/remove [find where name="discord-oneshot-test"]
    }
}
