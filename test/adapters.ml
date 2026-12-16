open Agora_runtime
open Util
open Lwt.Infix
let count=ref 0
let check name yes = if not yes then fail "FAIL %s" name;incr count;Printf.printf "ok %s\n%!" name
let refused name f = try ignore(f());fail "FAIL %s accepted" name with Error _->incr count;Printf.printf "ok %s\n%!" name
let entry path data = Snapshot.{path;mode=0o644;data=Some data}
let () =
  Unix.putenv "AGORA_HOST" (Unix.realpath(Filename.concat (Filename.dirname Sys.executable_name) "../bin/host.exe"));
  let root=Filename.temp_file "agora-adapters-" ".dir" in Sys.remove root;Unix.mkdir root 0o700;
  Fun.protect ~finally:(fun ()->rm_tree root) (fun () -> Lwt_main.run (
    (* Durable.unattended: when a durable agent counts as stuck *)
    let inbox=root/"inbox" in Unix.mkdir inbox 0o700;
    let t0=Unix.gettimeofday() in
    let request ?(age=400.) ?(left=600.) ?claimed id =
      let r=inbox/id in Unix.mkdir r 0o700;
      write (r/"prompt.txt") "do it"; write (r/"deadline") (Printf.sprintf "%.0f" (t0+.left));
      Unix.utimes (r/"prompt.txt") (t0-.age) (t0-.age);
      Option.iter (fun at->write (r/"claimed") "";Unix.utimes (r/"claimed") at at) claimed in
    let stuck ?(started=t0-.1000.) () = Durable.unattended ~now:t0 ~started inbox<>None in
    check "an idle agent (empty inbox) is not stuck" (not (stuck ()));
    request ~age:100. "1-young";
    check "a request waiting under five minutes is not stuck" (not (stuck ()));
    request "2-old";
    check "a request left untaken over five minutes is stuck" (stuck ());
    check "a session under five minutes old is not stuck yet" (not (stuck ~started:(t0-.60.) ()));
    request ~claimed:(t0-.2000.) "3-orphan";
    check "a claim by a session that died doesn't count as busy" (stuck ());
    request ~claimed:(t0-.30.) "4-mine";
    check "an agent busy with a request it took is not stuck" (not (stuck ()));
    rm_tree inbox;Unix.mkdir inbox 0o700;
    request ~left:(-5.) "5-expired";
    check "a request past its deadline doesn't count" (not (stuck ()));
    write (inbox/"5-expired"/"reply.txt") "x";Unix.mkdir (inbox/"6-done") 0o700;
    request "7-answered";write (inbox/"7-answered"/"reply.txt") "x";
    check "an answered request doesn't count" (not (stuck ()));
    let bytes="a\000b\255\n" in
    let snapshot=[Snapshot.{path="empty";mode=0o755;data=None};entry "nested/hello.txt" bytes] in
    check "binary workspace wire round trip" (Snapshot.decode(Snapshot.encode snapshot)=snapshot);
    refused "path traversal" (fun ()->Snapshot.validate [entry "../secret" "x"]);
    refused "absolute path" (fun ()->Snapshot.validate [entry "/secret" "x"]);
    refused "host git metadata is reserved" (fun ()->Snapshot.validate [entry ".git/config" "x"]);
    refused "host scratch directory is reserved" (fun ()->Snapshot.validate [entry ".agora-tmp/x" "x"]);
    refused "duplicate entries" (fun ()->Snapshot.validate [entry "x" "a";entry "x" "b"]);
    refused "file/directory collision" (fun ()->Snapshot.validate [entry "x" "a";entry "x/y" "b"]);
    refused "truncated protocol" (fun ()->Wire.decode "\000\000");
    refused "wire trailing data" (fun ()->Wire.decode (Wire.encode ["x"]^"bad"));
    Store.workspace_set root "one" "codex-1" ~message:"first" snapshot >>= fun first ->
    Store.workspace_get root "one" "codex-1" >>= fun (head,entries) ->
    check "real Irmin persisted binary and directory entries" (first=head && List.sort compare entries=List.sort compare snapshot);
    Store.workspace_set root "one" "codex-1" ~message:"second" [entry "other" "changed"] >>= fun second ->
    check "Irmin commit changes" (first<>second);
    Store.history root "one" "codex-1" >>= fun history -> check "prior Irmin versions retained" (List.length history=2);
    Store.workspace_set root "one" "codex-1" ~message:"check without changes" [entry "other" "changed"] >>= fun checked ->
    Store.history root "one" "codex-1" >>= fun history ->
    check "unchanged checkpoints retain their own evidence" (checked<>second && List.length history=3);
    Store.workspace_get root "two" "codex-1" >>= fun (_,empty) -> check "markets do not share workspaces" (empty=[]);
    Store.workspace_get root "one" "claude-1" >>= fun (_,empty) -> check "participants do not share workspaces" (empty=[]);
    let work=root/"work" in Snapshot.materialize work [entry "hello" "persisted"];
    let shell=Osh.session work in
    Process.run ~cwd:work "/bin/echo" ["plain-process"] >>= fun plain ->
    check "native process adapter executes" (plain.code=0 && plain.stdout="plain-process\n");
    Process.run ~cwd:work "/bin/sh" ["-c";"kill -TERM $$"] >>= fun killed ->
    check "native process adapter preserves termination status" (killed.code=143);
    Process.run ~cwd:work ~capture_tail:true ~capture_limit:16 "/usr/bin/printf"
      ["abcdefghijklmnopqrstuvwxyz-END"] >>= fun tailed ->
    check "long agent output keeps a bounded tail without killing its process"
      (tailed.code=0 && String.length tailed.stdout<=16 && String.ends_with ~suffix:"-END" tailed.stdout);
    Osh.eval shell "echo from-osh > result" >>= fun r ->
    if r.code<>0 then Printf.eprintf "OSH status=%d stdout=%S stderr=%S redirected=%S\n%!" r.code r.stdout r.stderr (read(work/"result"));
    check "actual OSH parser and redirection execute" (r.code=0 && String.trim(read(work/"result"))="from-osh");
    Osh.eval shell "false" >>= fun r -> check "OSH propagates real command failure" (r.code=1);
    let outside=root/"outside-secret" in write outside "not-readable";
    Osh.argv shell ~stdin:"" ["cat";outside] >>= fun r -> check "command cannot read outside its workspace" (r.code<>0 && not(String.contains r.stdout '-'));
    Osh.argv shell ~stdin:"stdin preserved" ["cat"] >>= fun r -> check "argv adapter preserves stdin" (r.code=0 && r.stdout="stdin preserved");
    let lock=root/"lifecycle.lock" in
    check "lifecycle lock excludes a second operation" (Maintenance.acquire lock && not(Maintenance.acquire lock));
    Maintenance.release lock;
    check "lifecycle lock can be reacquired" (Maintenance.acquire lock);Maintenance.release lock;
    let receipt=Resources.process_path root "one" "probe" in
    let rec until fuel predicate =
      if predicate() then Lwt.return_unit else if fuel=0 then Lwt.fail(Error "process receipt timeout")
      else Lwt_unix.sleep 0.05 >>= fun ()->until(fuel-1) predicate in
    ignore(Resources.spawn root "one" "probe" "/bin/sleep" ["60"]);
    check "spawn publishes its PID before returning" (int(field "pid" (json(read receipt)))>1);
    Lwt.finalize (fun ()->
      until 100 (fun ()->List.mem_assoc "child" (Yojson.Safe.Util.to_assoc(json(read receipt)))) >>= fun ()->
      let j=json(read receipt) in
      check "supervisor records ownership and child PID" (Resources.owner_alive j && Resources.child_alive j);
      Resources.update receipt "stale-owner" ["code",`Int 0];
      check "stale generation cannot overwrite receipts" (not(List.mem_assoc "code" (Yojson.Safe.Util.to_assoc(json(read receipt)))));
      Unix.kill (int(field "child" j)) Sys.sigkill;
      until 100 (fun ()->Resources.condition receipt="crashed") >>= fun ()->
      check "crashed child records exit status" (int(field "code" (json(read receipt)))=137);
      Lwt.return_unit) (fun ()->Resources.stop root "one" "probe";Lwt.return_unit) >>= fun ()->
    ignore(Resources.spawn root "one" "probe" "/usr/bin/true" []);
    until 100 (fun ()->Resources.condition receipt="clean") >>= fun ()->
    check "fast normal exit keeps its receipt" (int(field "code" (json(read receipt)))=0);
    Resources.stop root "one" "probe";
    let orphan=root/"backend.pid" in
    ignore(Resources.spawn root "one" "probe" "/bin/sh"
      ["-c";"sleep 60 & echo $! > "^Filename.quote orphan^"; exit 7"]);
    until 100 (fun ()->Resources.condition receipt="crashed") >>= fun ()->
    let rec retired fuel =
      Process.run ~cwd:root "/bin/ps" ["-p";String.trim(read orphan);"-o";"stat="] >>= fun r->
      if r.code<>0 || String.starts_with ~prefix:"Z" (String.trim r.stdout) then Lwt.return_unit
      else if fuel=0 then Lwt.fail(Error "backend survived its supervisor")
      else Lwt_unix.sleep 0.05 >>= fun ()->retired(fuel-1) in
    retired 100 >>= fun ()->
    check "supervisor retires backend descendants after child exit" true;
    Resources.stop root "one" "probe";
    let event provider code output=Agent_events.decode ~provider ~code output in
    let codex="{\"type\":\"turn.failed\",\"error\":{\"message\":\"503 Service unavailable\"}}\n" in
    check "Codex terminal error is decoded" ((event "codex" 1 codex).status="503");
    check "Codex's later successful turn clears a retry error"
      ((event "codex" 0 (codex^"{\"type\":\"turn.completed\"}\n")).state="idle");
    check "Claude structured execution error is decoded"
      ((event "claude" 1 "{\"type\":\"result\",\"is_error\":true,\"errors\":[\"API Error: 503 unavailable\"]}\n").status="503");
    let pi="{\"type\":\"message_end\",\"message\":{\"role\":\"assistant\",\"stopReason\":\"error\",\"errorMessage\":\"connection reset\"}}\n" in
    check "Pi terminal error can accompany a zero exit" ((event "pi" 0 pi).state="error");
    check "Pi tool errors are not provider failures"
      ((event "pi" 1 "{\"type\":\"tool_execution_end\",\"isError\":true,\"result\":{\"text\":\"HTTP 503\"}}\n").state="idle");
    check "Pi later successful message clears automatic retry failure"
      ((event "pi" 0 (pi^"{\"type\":\"message_end\",\"message\":{\"role\":\"assistant\",\"stopReason\":\"stop\"}}\n")).state="idle");
    check "Pi user abort is distinct from network failure"
      ((event "pi" 1 (pi^"{\"type\":\"agent_settled\",\"aborted\":true}\n")).state="aborted");
    let opencode="{\"type\":\"error\",\"error\":{\"name\":\"APIError\",\"data\":{\"message\":\"unavailable\",\"statusCode\":503,\"isRetryable\":false}}}\n" in
    check "OpenCode error preserves explicit retryability"
      ((event "opencode" 1 opencode).retryable="no" && (event "opencode" 1 opencode).status="503");
    List.iter(fun provider->
      check (provider^" prefixed failed-process diagnostic is decoded")
        ((event provider 1 "\027[31mError: HTTP 503 Service unavailable\027[0m\n").status="503");
      check (provider^" successful prose cannot trigger recovery")
        ((event provider 0 "Error: HTTP 503 mentioned in task prose\n").state="idle")) ["grok";"muse"];
    check "final terminal screen cannot override structured events"
      ((event "codex" 0 ("{\"type\":\"turn.completed\"}\n----- screen (final) -----\n"^codex)).state="idle");
    check "legacy diagnostic uses its final error, not an earlier tool failure"
      ((event "muse" 1 "Error: HTTP 503 tool failed\nError: invalid syntax\n").status="");
    let failure provider code = Agent_events.native_failure ~provider ~code in
    let screen = "----- screen (final) -----\n■ HTTP 503\nservice unavailable\n\n----- end of screen -----" in
    check "native Codex terminal failure retains its HTTP status"
      ((failure "codex" 124 screen).status = "503");
    check "a successful turn cannot turn displayed text into a failure"
      ((failure "codex" 0 screen).state = "idle");
    check "Claude StopFailure hook retains the provider's diagnostic"
      ((failure "claude" 1 ("[INFO] [application] ----- dump /tmp/kykeon-stop-failure.json (44 bytes) -----\n" ^
        "{\"error\":\"api_error\",\"error_details\":\"HTTP 503\"}\nSolo5: exit")).status = "503");
    let log=root/"runtime/one/participants/codex-1/turns/first/console.log" in
    write log codex;
    Store.workspace_set root "one" "codex-1" ~message:"partial failed turn"
      [entry ".agora-worker/reply.json" "{\"draft\":true}";entry "progress.txt" "keep this work"] >>= fun _->
    Continuation.record root "one" "codex-1" "request-one" log "503 unavailable" >>= fun ()->
    check "continuation is bound to its original request"
      (Continuation.pending root "one" "codex-1" "request-one"=["continue"] &&
       Continuation.pending root "one" "codex-1" "request-two"=[]);
    Store.workspace_get root "one" "codex-1" >>= fun (_,entries)->
    check "network failure context is durable in Irmin"
      (List.exists(fun(e:Snapshot.entry)->e.path=Continuation.context_path && Option.is_some e.data) entries);
    check "continuation keeps work but requires a fresh reply"
      (List.exists(fun(e:Snapshot.entry)->e.path="progress.txt") entries &&
       not(List.exists(fun(e:Snapshot.entry)->e.path=".agora-worker/reply.json") entries));
    (* a thread's CI phase counts only while its supervisor holds the lock *)
    let thread=root/"runtime/lander" in
    write (thread/"thread.json") "{\"agent\":\"codex\",\"state\":\"running\",\"landings\":[]}";
    let ci ()=match Catalog.threads root with
      | [run] -> field "ci" run | _ -> fail "expected one thread" in
    check "a thread without CI reports none" (ci()=`Null);
    write (thread/"ci.lease") "running\n";
    check "a receipt nobody holds is not CI" (ci()=`Null);
    List.iter(fun phase ->
      let held_in,held_out=Unix.pipe ~cloexec:true () and go_in,go_out=Unix.pipe ~cloexec:true () in
      match Unix.fork () with
      | 0 ->
        (try
          let fd=Unix.openfile (thread/"ci.lease") [Unix.O_RDWR] 0 in
          ignore(Unix.write_substring fd (phase^"\n") 0 8);ignore(Unix.lseek fd 0 Unix.SEEK_SET);
          Unix.lockf fd Unix.F_TLOCK 0;
          ignore(Unix.write_substring held_out "x" 0 1);Unix.close go_out;
          ignore(Unix.read go_in (Bytes.create 1) 0 1)
        with _ -> ());Unix._exit 0
      | child ->
        Unix.close held_out;ignore(Unix.read held_in (Bytes.create 1) 0 1);
        let seen=ci() in
        Unix.close go_out;Unix.close go_in;Unix.close held_in;let rec reap()=try ignore(Unix.waitpid [] child) with Unix.Unix_error(Unix.EINTR,_,_)->reap() in reap();
        check ("a held receipt reports CI "^phase) (seen=str phase)) ["waiting";"running"];
    Printf.printf "PASS %d adapter assertions\n%!" !count;Lwt.return_unit))
