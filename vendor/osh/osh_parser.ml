(* Adapted from jsthomas/simple-ocaml-shell; see LICENSE and UPSTREAM.json. *)
let print_error () =
  Printf.fprintf stderr "An error has occurred\n";
  flush stderr


type exec = {
  executable: string;
  arguments: string list;
  output: string option;
}


type line =
  | NoOp
  | ChangeDirectory of string
  | PathChange of string list
  | Executable of exec list
  | Quit


module Parser = struct
  open Angstrom

  let is_whitespace = function
  | '\x20' | '\x0a' | '\x0d' | '\x09' -> true
  | _ -> false

  let is_token_char = function
    | '&' | '>' -> false
    | x -> not @@ is_whitespace x

  let ws = take_while is_whitespace
  let token = take_while1 is_token_char  <* ws
    >>= (fun tok ->
        if tok = "cd" then fail "cd is not a valid token"
        else return tok
      )

  let amp = char '&' <* ws
  let redir = char '>' <* ws
  let quit = string "exit" <* ws
  let cd = string "cd" <* ws
  let path = string "path" <* ws

  let exec_parser =
    many token >>= (fun tokens -> match tokens with
        | [] -> return @@ None
        | executable::arguments ->
          choice [
            redir *> token >>= (fun filename ->
                return @@ Some {executable; arguments; output=Some filename});
            return @@ Some {executable; arguments; output=None}
          ]
        )

  let shell_parser =
    choice [
      quit *> return Quit;
      cd *> token >>= (fun dir -> return @@ ChangeDirectory dir);
      path *> many token >>= (fun paths -> return @@ PathChange paths);
      sep_by amp exec_parser >>= (
        fun execs ->
          let notnulls = List.filter Option.is_some execs in
          let values = List.map Option.get notnulls in
          return @@ Executable values
      )
    ]

  let parse_line l =
    match String.trim l with
    | "" -> Result.Ok NoOp
    | trimmed -> Angstrom.parse_string ~consume:All shell_parser trimmed
end


