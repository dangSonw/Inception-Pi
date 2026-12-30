#!/usr/bin/env bash
# Execute INSIDE the licensed A733 Pegasus v3 compiler environment, after source env.sh v3.
set -euo pipefail
job=$(realpath "${1:?Usage: bash exporter/compile.sh /absolute/export-work}")
export VSIMULATOR_CONFIG=VIP9000NANODI_PLUS_PID0X1000003B
export VSIMULATOR_SHADER_CORE_COUNT=1
: "${VIV_SDK:?Set VIV_SDK to the vendor Vivante cmdtools directory}"
: "${PEGASUS:?Set PEGASUS to the vendor pegasus.py or pegasus executable}"
tool=("$PEGASUS")
[[ "$PEGASUS" != *.py ]] || tool=(python3 "$PEGASUS")
for part in stem block vit01 vit04 vit08 vit12 vit16 vit20 vit24 vit28 neck decoder; do
    precision=int8
    quantizer=perchannel_symmetric_affine
    case "$part" in vit24|vit28|neck|decoder) precision=int16; quantizer=dynamic_fixed_point;; esac
    cd "$job/$part"
    find "$job/$part" -maxdepth 1 -name 'cal*.npy' -print | sort > dataset.txt
    test "$(wc -l < dataset.txt)" -ge 16
    "${tool[@]}" import onnx --model "$job/$part.onnx" --output-model sam.json --output-data sam.data
    "${tool[@]}" generate inputmeta --model sam.json --separated-database --input-meta-output input.yml
    "${tool[@]}" generate postprocess-file --model sam.json --postprocess-file-output post.yml
    sed -i -e 's/category: image/category: undefined/g' -e 's/reverse_channel: true/reverse_channel: false/g' input.yml
    args=(--model sam.json --model-data sam.data --with-input-meta input.yml --model-quantize sam.quantize)
    "${tool[@]}" quantize "${args[@]}" --device CPU --rebuild --iterations "$(wc -l < dataset.txt)" --quantizer "$quantizer" --qtype "$precision"
    "${tool[@]}" export ovxlib "${args[@]}" --dtype quantized --postprocess-file post.yml --pack-nbg-unify --optimize "$VSIMULATOR_CONFIG" --viv-sdk "$VIV_SDK" --target-ide-project linux64 --output-path wksp/sam
    nb=$(find wksp_nbg_unify -name network_binary.nb -size +0c -print -quit)
    test -n "$nb"
    cp "$nb" "$job/${part}_${precision}.nb"
    cp "$(dirname "$nb")/nbg_meta.json" "$job/${part}_${precision}.json"
done
echo 'Compile complete. Run export.py pack --source with this directory.'
