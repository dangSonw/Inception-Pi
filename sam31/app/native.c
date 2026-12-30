/* VIPLite 2.0. Input and output arrays are owned by the caller. */
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include "vip_lite.h"

#define MAX_IO 8
#define CHECK(call) do { status = (call); if (status != VIP_SUCCESS) { \
    fprintf(stderr, "%s failed (%d)\n", #call, status); goto done; } } while (0)

static vip_status_e create_io(vip_network net, unsigned index, int output, vip_buffer *buf) {
    vip_buffer_create_params_t p = {0};
    vip_status_e status;
    unsigned i = index;
    vip_status_e (*query)(vip_network, vip_uint32_t, vip_enum, void *) =
        output ? vip_query_output : vip_query_input;
    CHECK(query(net, i, VIP_BUFFER_PROP_NUM_OF_DIMENSION, &p.num_of_dims));
    if (p.num_of_dims > 6) return VIP_ERROR_INVALID_ARGUMENTS;
    CHECK(query(net, i, VIP_BUFFER_PROP_SIZES_OF_DIMENSION, p.sizes));
    CHECK(query(net, i, VIP_BUFFER_PROP_DATA_FORMAT, &p.data_format));
    CHECK(query(net, i, VIP_BUFFER_PROP_QUANT_FORMAT, &p.quant_format));
    if (p.quant_format == VIP_BUFFER_QUANTIZE_DYNAMIC_FIXED_POINT) {
        CHECK(query(net, i, VIP_BUFFER_PROP_FIXED_POINT_POS, &p.quant_data.dfp.fixed_point_pos));
    } else if (p.quant_format == VIP_BUFFER_QUANTIZE_TF_ASYMM) {
        CHECK(query(net, i, VIP_BUFFER_PROP_TF_SCALE, &p.quant_data.affine.scale));
        CHECK(query(net, i, VIP_BUFFER_PROP_TF_ZERO_POINT, &p.quant_data.affine.zeroPoint));
    }
    CHECK(vip_create_buffer(&p,sizeof(p),buf));
done:
    return status;
}

static vip_status_e copy_io(vip_buffer buffer, void *array, size_t bytes, int output) {
    if (!array || bytes != vip_get_buffer_size(buffer)) return VIP_ERROR_INVALID_ARGUMENTS;
    void *mapped = vip_map_buffer(buffer);
    if (!mapped) return VIP_ERROR_FAILURE;
    vip_status_e status = VIP_SUCCESS;
    if (output) {
        CHECK(vip_flush_buffer(buffer, VIP_BUFFER_OPER_TYPE_INVALIDATE));
        memcpy(array, mapped, bytes);
    } else {
        memcpy(mapped, array, bytes);
        CHECK(vip_flush_buffer(buffer, VIP_BUFFER_OPER_TYPE_FLUSH));
    }
done:
    vip_unmap_buffer(buffer);
    return status;
}

typedef struct {
    vip_network net;
    vip_buffer buffers[MAX_IO];
    unsigned inputs, outputs;
    int prepared;
} sam_network;

void sam_close(sam_network *model) {
    if (!model) return;
    if (model->prepared) vip_finish_network(model->net);
    for (unsigned i = 0; i < MAX_IO; i++) {
        if (model->buffers[i]) vip_destroy_buffer(model->buffers[i]);
    }
    if (model->net) vip_destroy_network(model->net);
    free(model);
}

/* The caller owns one vip_init / vip_destroy pair around a group of networks. */
int sam_open(const char *file, unsigned n_in, unsigned n_out, sam_network **out) {
    if (!out || !file || n_in > MAX_IO || n_out > MAX_IO - n_in)
        return VIP_ERROR_INVALID_ARGUMENTS;
    *out = NULL;
    sam_network *model = calloc(1, sizeof(*model));
    if (!model) return VIP_ERROR_OUT_OF_MEMORY;
    vip_status_e status;
    CHECK(vip_create_network(file, 0, VIP_CREATE_NETWORK_FROM_FILE, &model->net));
    CHECK(vip_query_network(model->net, VIP_NETWORK_PROP_INPUT_COUNT, &model->inputs));
    CHECK(vip_query_network(model->net, VIP_NETWORK_PROP_OUTPUT_COUNT, &model->outputs));
    if (n_in != model->inputs || n_out != model->outputs) {
        status = VIP_ERROR_INVALID_ARGUMENTS;
        goto done;
    }
    for (unsigned i = 0; i < n_in; i++)
        CHECK(create_io(model->net, i, 0, &model->buffers[i]));
    for (unsigned i = 0; i < n_out; i++)
        CHECK(create_io(model->net, i, 1, &model->buffers[n_in + i]));
    CHECK(vip_prepare_network(model->net));
    model->prepared = 1;
    for (unsigned i = 0; i < n_in; i++)
        CHECK(vip_set_input(model->net, i, model->buffers[i]));
    for (unsigned i = 0; i < n_out; i++)
        CHECK(vip_set_output(model->net, i, model->buffers[n_in + i]));
    *out = model;
    return VIP_SUCCESS;
done:
    sam_close(model);
    return status;
}

int sam_infer(sam_network *model, void **arrays, size_t *bytes) {
    if (!model || !arrays || !bytes) return VIP_ERROR_INVALID_ARGUMENTS;
    vip_status_e status;
    for (unsigned i = 0; i < model->inputs; i++)
        CHECK(copy_io(model->buffers[i], arrays[i], bytes[i], 0));
    CHECK(vip_run_network(model->net));
    for (unsigned i = model->inputs; i < model->inputs + model->outputs; i++)
        CHECK(copy_io(model->buffers[i], arrays[i], bytes[i], 1));
done:
    return status;
}

/* Fixed-shape ViT groups can pass the output buffer directly to the next group.
 * The caller checks tensor layouts and quantization before starting the chain. */
int sam_vit_stage(sam_network *model, sam_network *previous, void *src, void *dst, size_t bytes) {
    if (!model || model->inputs != 1 || model->outputs != 1 ||
        vip_get_buffer_size(model->buffers[0]) != bytes ||
        vip_get_buffer_size(model->buffers[1]) != bytes)
        return VIP_ERROR_INVALID_ARGUMENTS;
    vip_status_e status;
    if (previous) {
        if (previous->inputs != 1 || previous->outputs != 1 ||
            vip_get_buffer_size(previous->buffers[1]) != bytes)
            return VIP_ERROR_INVALID_ARGUMENTS;
        CHECK(vip_set_input(model->net, 0, previous->buffers[1]));
    } else {
        CHECK(copy_io(model->buffers[0], src, bytes, 0));
    }
    status = vip_run_network(model->net);
    if (previous) {
        vip_status_e restored = vip_set_input(model->net, 0, model->buffers[0]);
        if (status == VIP_SUCCESS) status = restored;
    }
    if (status == VIP_SUCCESS && dst)
        status = copy_io(model->buffers[1], dst, bytes, 1);
done:
    return status;
}

/* Preserve the single-network ABI for callers with a small memory budget. */
int sam_run(const char *file, unsigned n_in, unsigned n_out, void **arrays, size_t *bytes) {
    sam_network *model = NULL;
    vip_status_e status = vip_init();
    if (status != VIP_SUCCESS) return status;
    CHECK(sam_open(file, n_in, n_out, &model));
    CHECK(sam_infer(model, arrays, bytes));
done:
    sam_close(model);
    vip_destroy();
    return status;
}
