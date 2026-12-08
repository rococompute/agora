(* Decode agent output into facts. The Soma recovery policy decides which
   terminal errors permit another turn; silence and tool failures are not errors. *)
type terminal = { state:string; status:string; retryable:string; message:string }
let idle = {state="idle";status="";retryable="unknown";message=""}
let member key = function `Assoc xs->Option.value ~default:`Null (List.assoc_opt key xs)|_->`Null
let text = function `String s->s|_->""
let clip s = if String.length s>4096 then String.sub s 0 4096 else s
let plain s =
  let b=Buffer.create(String.length s) in
  let rec loop i = if i<String.length s then
    if s.[i]='\027' && i+1<String.length s && s.[i+1]='[' then csi(i+2)
    else (if s.[i]<>'\r' then Buffer.add_char b s.[i];loop(i+1))
  and csi i = if i<String.length s then
    if s.[i]>='@' && s.[i]<='~' then loop(i+1) else csi(i+1) in
  loop 0;Buffer.contents b
let http_status s =
  let rec scan i =
    if i+3>String.length s then "" else
    let digit c=c>='0' && c<='9' in
    if (i=0 || not(digit s.[i-1])) &&
       (s.[i]='4' || s.[i]='5') && digit s.[i+1] && digit s.[i+2] &&
       (i+3=String.length s || not(digit s.[i+3])) then String.sub s i 3
    else scan(i+1) in scan 0
let error ?(status="") ?(retryable="unknown") message =
  let message=clip(String.lowercase_ascii(plain message)) in
  {state="error";status=(if status="" then http_status message else status);retryable;message}
let error_object e =
  let data=match member "data" e with `Assoc _ as d->d|_->e in
  let message=text(member "message" data) in
  let name=text(member "name" e) in
  let status=match member "statusCode" data with `Int n->string_of_int n|_->"" in
  let retryable=match member "isRetryable" data with `Bool true->"yes"|`Bool false->"no"|_->"unknown" in
  error ~status ~retryable (name^" "^message)
let decode ~provider ~code output =
  let result=ref idle and hint=ref "" in
  let message m =
    if text(member "role" m)="assistant" then
      match text(member "stopReason" m) with
      | "error" -> result:=error(text(member "errorMessage" m))
      | "aborted" -> result:={idle with state="aborted"}
      | "stop"|"length"|"toolUse" -> result:=idle
      | _->() in
  let rec before_screen acc = function
    | []->List.rev acc
    | line::_ when String.starts_with ~prefix:"----- screen (final)" (String.trim line)->List.rev acc
    | line::rest->before_screen(line::acc) rest in
  let lines=before_screen [] (String.split_on_char '\n' (plain output)) in
  let rec records = function
    | []->()
    | line::rest ->
      (* Raw output is complete; the final screen repeats a wrapped tail. *)
      let line=String.trim line in
      if String.starts_with ~prefix:"----- screen (final)" line then () else begin
        (try
          let j=Yojson.Safe.from_string line in
          let kind=text(member "type" j) in
          (match provider,kind with
           | "codex","turn.failed" -> result:=error_object(member "error" j)
           | "codex","error" -> hint:=text(member "message" j)
           | "codex","turn.completed" -> result:=idle;hint:=""
           | "claude","result" ->
             if member "is_error" j=`Bool true then
               let errors=match member "errors" j with `List xs->List.map text xs|_->[] in
               result:=error(String.concat "\n" (text(member "result" j)::errors))
             else (result:=idle;hint:="")
           | "pi",("message_end"|"turn_end") -> message(member "message" j)
           | "pi","auto_retry_end" when member "success" j=`Bool false -> result:=error(text(member "finalError" j))
           | "pi","agent_settled" when member "aborted" j=`Bool true -> result:={idle with state="aborted"}
           | "opencode","error" -> result:=error_object(member "error" j)
           | "opencode","step_finish" when text(member "reason" (member "part" j))="stop" -> result:=idle
           | _->())
        with Yojson.Json_error _->());
        records rest
      end in
  records lines;
  if code<>0 && (!result).state="idle" then begin
    let remaining=ref 0 and diagnostics=ref [] in
    List.iter(fun line->
      let line=String.lowercase_ascii(String.trim line) in
      if List.exists(fun prefix->String.starts_with ~prefix line)
          ["error:";"error ";"api error:";"fatal:";"network error:"] then
        (remaining:=4;diagnostics:=[line])
      else if !remaining>0 then (decr remaining;diagnostics:=line::!diagnostics)) lines;
    let message=String.concat "\n" (!hint::List.rev !diagnostics) |> String.trim in
    if message<>"" then result:=error message
  end;
  !result
(* A failed native turn leaves a Claude StopFailure hook payload or a
   Codex terminal error in Kykeon's final rendered screen. *)
let native_failure ~provider ~code output =
  if code = 0 then idle else
  let lines = String.split_on_char '\n' output |> List.map String.trim in
  let rec after prefix = function
    | [] -> []
    | line::rest -> if String.starts_with ~prefix line then rest else after prefix rest in
  let rec paragraph = function
    | [] | ""::_ -> []
    | line::rest when not (String.starts_with ~prefix:"-----" line) -> line::paragraph rest
    | _ -> [] in
  if provider = "codex" then
    let rec diagnostic = function
      | [] -> idle
      | line::_ when String.starts_with ~prefix:"----- end of screen" line -> idle
      | line::rest when String.starts_with ~prefix:"■ " line ->
        error (String.concat " " (line::paragraph rest))
      | _::rest -> diagnostic rest in
    diagnostic (after "----- screen (final)" lines)
  else if provider = "claude" then
    let prefix = "----- dump /tmp/kykeon-stop-failure.json (" in
    let rec payload = function
      | [] -> idle
      | line::rest when List.exists (String.starts_with ~prefix) (String.split_on_char ']' line |> List.map String.trim) ->
        (try
          let j = Yojson.Safe.from_lexbuf (Yojson.Safe.init_lexer ()) ~stream:true
            (Lexing.from_string (String.concat "\n" rest)) in
          error (String.concat " " (List.map (fun k -> text (member k j))
            ["error";"error_details";"last_assistant_message"]))
        with Yojson.Json_error _ -> error "Claude StopFailure")
      | _::rest -> payload rest in
    payload lines
  else idle

let fields t = [t.state;t.status;t.retryable;t.message]
