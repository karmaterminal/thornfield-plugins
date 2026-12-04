# RouterOS API access

Use the SSH helper's `api` topic to inventory service names, ports and enabled flags. Keep SSH as the default for the plugin. Enable an additional transport only when a client needs it. Both API transports below apply to RouterOS. SwOS has its own IPv4 browser management interface.

| Interface | Transport and credentials | Read example |
| --- | --- | --- |
| REST | HTTPS via `www-ssl`, normally TCP 443, under `/rest`. HTTP Basic credentials travel inside TLS. The current manual documents a custom account with `read,api,rest-api`. | GET a resource and send an explicit `.proplist` query. |
| Native API | RouterOS length-prefixed sentences over `api-ssl`, normally TCP 8729. Use a RouterOS API client with `read,api` and certificate verification. | Send a print command followed by a property list and the sentence terminator. |

Use a certificate matching the management DNS name and a CA trusted by the client. For native API-SSL, configure the server certificate explicitly. Restrict the service and the input firewall to the management client's source. Preserve any existing WebFig management clients when changing `www-ssl`. Plain HTTP and TCP 8728 expose credentials in transit. REST requires no native API listener even on builds where the user's group requires the `api` policy.

Interactive REST inventory of the existing Discord loader, with curl prompting for the password:

```sh
curl --fail --silent --show-error --cacert switch-ca.pem --user switch-reader \
  --get 'https://switch.example.net/rest/system/script' \
  --data-urlencode 'name=discord-send' --data-urlencode '.proplist=name,owner,policy,run-count'
```

Expect one matching JSON object in a list and allow `.id`. RouterOS REST commonly encodes numbers and booleans as strings. Validate the shape and select only the requested fields before logging. Check status and response separately. A 401 indicates authentication trouble; 403/permission errors call for checking the service, account group and requested operation. Use a protected credential file or the client's secret store for unattended clients.

The equivalent native query consists of these protocol words. Supply them to the library as a single sentence, then read records until `!done`; handle `!trap` or `!fatal` as failure.

```text
/system/script/print
=.proplist=name,owner,policy,run-count
?name=discord-send
<end of sentence>
```

For configuration APIs, REST PUT generally creates a record, PATCH updates one, DELETE removes one, and POST invokes RouterOS commands. Refetch the specific record and its current ID before changing it. A timeout after creation or execution leaves the outcome uncertain. Read back before retrying, especially for an action that sends a message. Keep `source`, `on-event`, probe bodies, environment values and unfiltered configuration out of inventory calls.

[RouterOS REST](https://manual.mikrotik.com/docs/developer-guides/rest-api/) · [Native API protocol](https://manual.mikrotik.com/docs/developer-guides/api/)
