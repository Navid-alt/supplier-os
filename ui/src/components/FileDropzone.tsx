import { useRef, useState } from "react";
import { t } from "../i18n";

export default function FileDropzone({
  onFiles,
}: {
  onFiles: (files: FileList | null) => void;
}) {
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);

  return (
    <>
      <div
        role="button"
        tabIndex={0}
        aria-label={t("capture.dropzone")}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          onFiles(e.dataTransfer.files);
        }}
        onClick={() => picker.current?.click()}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            picker.current?.click();
          }
        }}
        className={`border-2 border-dashed rounded-xl p-6 text-center
          cursor-pointer text-sm focus:outline-none focus:ring-2 focus:ring-indigo-400 ${
            dragging
              ? "border-indigo-400 bg-indigo-50 text-indigo-700"
              : "border-slate-300 text-slate-500 hover:bg-slate-50"
          }`}
      >
        {t("capture.dropzone")} <u>{t("capture.dropzoneChoose")}</u>
        <div className="text-xs mt-1">{t("capture.dropzoneHint")}</div>
      </div>
      <input
        ref={picker}
        type="file"
        multiple
        tabIndex={-1}
        className="hidden"
        onChange={(e) => {
          onFiles(e.target.files);
          e.target.value = "";
        }}
      />
    </>
  );
}
