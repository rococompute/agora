(* The application is Soma; these are its foreign effect entry points. *)
let call = Agora_runtime.Driver.call
let arguments () = List.tl(Array.to_list Sys.argv)
let output s = print_endline s; true
let report s = prerr_endline s; false
let quit ok = exit (if ok then 0 else 1)
