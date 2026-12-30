"""Regenerate all twelve Quality graphs and matched calibration tensors from .pt."""
from pathlib import Path
import json
import cv2
import numpy as np
import torch
from torch import nn
from .model import ROOT, SIZE, Neck, MaskHead, load_model
from .graphs import Block, Decoder


@torch.inference_mode()
def prepare(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    torch.set_num_threads(3)
    model = load_model()
    trunk = model.image_encoder.vision_backbone.trunk
    neck, decoder = Neck(model).eval(), Decoder(model).eval()
    original_head = MaskHead(model).eval()
    prompt = model.sam_prompt_encoder
    np.savez(destination/"initial.npz", pos=trunk.pos_embed[:, 1:].reshape(1,24,24,1024).numpy(),
             scale=trunk.ln_pre.weight.numpy(), bias=trunk.ln_pre.bias.numpy())
    np.savez(destination/"prompt.npz", corners=torch.cat([prompt.point_embeddings[i].weight for i in (2,3)]).numpy(),
             matrix=prompt.pe_layer.positional_encoding_gaussian_matrix.numpy())
    source = ROOT/"calibration/export_images"
    records = json.loads((source/"samples.json").read_text())
    if len(records)<16:
        raise ValueError("At least sixteen representative calibration images are required")
    groups = [("block",0,1),("vit01",1,4),("vit04",4,8),("vit08",8,12),("vit12",12,16),
              ("vit16",16,20),("vit20",20,24),("vit24",24,28),("vit28",28,32)]
    modules = {name: nn.Sequential(*(Block(trunk.blocks[i]) for i in range(a,b))).eval() for name,a,b in groups}

    def save(name, module, tensor, index, outputs):
        folder = destination/name
        folder.mkdir(exist_ok=True)
        np.save(folder/f"cal{index:03d}.npy", tensor.numpy())
        if index==0:
            torch.onnx.export(module, tensor, str(destination/(name+".onnx")), dynamo=False,
                opset_version=13, input_names=["input"], output_names=outputs)

    for index, record in enumerate(records):
        image = cv2.imread(str(source/(record["name"]+".jpg")))
        if image is None:
            raise FileNotFoundError(record["name"])
        h,w = image.shape[:2]
        rgb = cv2.resize(image,(SIZE,SIZE))[:,:,::-1]
        tensor = torch.from_numpy(np.ascontiguousarray(rgb.transpose(2,0,1)[None],dtype=np.float32)/127.5-1)
        box = torch.tensor([record["box"]],dtype=torch.float32)*torch.tensor([SIZE/w,SIZE/h]*2)
        save("stem",trunk.patch_embed.proj,tensor,index,["patch"])
        patch = trunk.patch_embed.proj(tensor)
        tokens = trunk.ln_pre(patch.permute(0,2,3,1)+trunk.pos_embed[:,1:].reshape(1,24,24,1024))
        for name,start,stop in groups:
            module = modules[name]
            save(name,module,tokens,index,["tokens"])
            output = module(tokens)
            if index==0:
                reference = tokens
                for block in trunk.blocks[start:stop]:
                    reference = block(reference)
                torch.testing.assert_close(output,reference,rtol=.001,atol=.001)
            tokens = output
        vision = tokens.permute(0,3,1,2).contiguous()
        save("neck",neck,vision,index,["high","mid","low"])
        pyramid = neck(vision)
        sparse = prompt._embed_boxes(box)
        packed = torch.cat([value.reshape(-1) for value in (*pyramid,sparse)]).reshape(1,1,1153,512)
        masks,scores = decoder(packed)
        selected,_ = model.sam_mask_decoder._dynamic_multimask_via_stability(masks,scores.reshape(1,4))
        torch.testing.assert_close(selected,original_head(*pyramid,box),rtol=.001,atol=.001)
        save("decoder",decoder,packed,index,["masks","scores"])
        print(f"Calibration {index+1}/{len(records)}: {record['name']}",flush=True)
    print(f"Prepared {destination}. Compile with the licensed A733 Pegasus v3 environment.")
