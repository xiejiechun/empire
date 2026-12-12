import { useState } from "react";
import { libraryKey, readLibrary, type Library } from "./selectionModel";

export function useSelectionLibrary() {
  const [initial] = useState(() => {
    try { return { library:readLibrary(), error:"" }; }
    catch(e) { return {library:{factors:[],plans:[]} as Library, error:String(e)}; }
  });
  const [library,setLibrary] = useState(initial.library);
  const [message,setMessage] = useState(initial.error);
  function persist(changes: Pick<Library, "plans"> | Required<Pick<Library, "studies">> | Required<Pick<Library, "observations">>) {
    if(initial.error) throw Error(initial.error);
    const next = { ...readLibrary(), ...changes };
    localStorage.setItem(libraryKey,JSON.stringify(next));
    setLibrary(next);
  }
  return {library, persist, message, setMessage};
}
