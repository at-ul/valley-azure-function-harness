(function executeRule(current, previous) {
    if (!current.state.changesTo('approved')) {
        return;
    }

    var item = new GlideRecord('sc_req_item');
    if (!item.get(current.getValue('sysapproval')) ||
        item.getValue('cat_item') !== 'f210e7153b099b10b2b3801f23e45a2b' ||
        item.getValue('short_description') !== 'ValleyBankInfra Azure Function dev [' + item.getValue('number') + ']' ||
        current.getValue('sys_created_by') !== item.getValue('sys_created_by')) {
        return;
    }

    try {
        var message = new sn_ws.RESTMessageV2('ValleyBankInfra Azure Function approval', 'Post');
        message.setRequestBody(JSON.stringify({
            event: 'valley.azure_function.approved',
            approval_id: current.getUniqueValue()
        }));
        message.executeAsync();
    } catch (error) {
        gs.error('Could not send the ValleyBankInfra approval for ' + item.getValue('number') + ' to Harness.');
    }
})(current, previous);
